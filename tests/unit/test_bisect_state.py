"""Pure evidence and capability tests: no localized stdout result inference."""
import pytest

from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.domain.models.bisect import BisectPhase, BisectState
from git_visualizer.domain.models.operation import GitOperationKind, GitOperationState
from git_visualizer.infrastructure.git.bisect import parse_graph, parse_log, parse_trees
from git_visualizer.infrastructure.git.bisect_markers import found_markers
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from git_visualizer.infrastructure.git.git_repository import _classify_operation_markers
from git_visualizer.infrastructure.git.safe_operation import safe_git_operation

A, B, C = "1"*40, "2"*40, "3"*40


@pytest.mark.parametrize("word", ["'bad'", "bad"])
def test_terminal_log_variants_are_data_not_execution(word):
    prefix = f"git bisect start '{C}' '{A}' '--'\ngit bisect good {B}\n"
    first, possible, exhausted = parse_log((prefix+f"# first {word} commit: [{C}] title\n").encode(),
                                           C,A,[["good",B]])
    assert first==C and not possible and not exhausted
    first, possible, exhausted = parse_log((prefix+"# only skipped commits left to test\n"+
        f"# possible first {word} commit: [{B}] subject\n# possible first {word} commit: [{C}] subject\n").encode(),
        C,A,[["good",B]])
    assert first is None and possible=={B,C} and exhausted
    for extra in ("git bisect run arbitrary\n", "echo arbitrary\n", f"git bisect bad {B}\n"):
        with pytest.raises(GitLocalReadUnavailable):
            parse_log((prefix+extra).encode(),C,A,[["good",B]])


def test_graph_and_tree_proof_reject_missing_duplicate_or_disconnected():
    assert parse_graph(f"{C} {B}\n{B} {A}\n".encode(),C)=={C:(B,),B:(A,)}
    for raw in (b"",f"{B} {A}\n".encode(),f"{C} {B}\n{A}\n".encode(),
                f"{C} {B}\n{C} {A}\n".encode(), f"{C} {B}\n{B} {C}\n".encode()):
        with pytest.raises(GitLocalReadUnavailable):
            parse_graph(raw,C)
    assert parse_trees(f"{C}\0{A}\n".encode())=={C:A}
    with pytest.raises(GitLocalReadUnavailable):
        parse_trees(f"{C}\0{A}\n{C}\0{B}\n".encode())


def test_empty_native_ref_dir_not_operation_orphan_is_unknown(tmp_path):
    p=tmp_path/"refs"/"bisect"
    p.mkdir(parents=True)
    assert not found_markers(tmp_path)
    (tmp_path/"BISECT_EXPECTED_REV").write_bytes(A.encode()+b"\n")
    assert found_markers(tmp_path)=={"BISECT_EXPECTED_REV"}
    classified=_classify_operation_markers({"BISECT_EXPECTED_REV":tmp_path/"BISECT_EXPECTED_REV",
                                           "refs/bisect":p})
    assert classified.kind is GitOperationKind.UNKNOWN
    (p/"bad").write_bytes(C.encode()+b"\n")
    assert "refs/bisect" in found_markers(tmp_path)


def test_no_generic_operation_capabilities_for_bisect():
    bisect=BisectState(phase=BisectPhase.CANDIDATE,branch="refs/heads/main",original_head=C,
                       current_origin=C,candidate=B)
    state=GitOperationService._with_capabilities(GitOperationState(kind=GitOperationKind.BISECT,bisect=bisect),())
    assert state.bisect.can_mark and state.bisect.can_finish
    assert not state.can_continue and not state.can_skip and not state.can_abort
    assert safe_git_operation(["bisect","good",B]).display == "git bisect good <…>"
    assert safe_git_operation(["bisect","run","secret"]).type_name == "unknown"
