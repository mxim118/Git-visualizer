from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitOutputParseError


A, B = "a"*40, "b"*40


def test_partial_state_without_confirmed_conflict_preserves_git_error():
    from git_visualizer.application.services.branch_service import RebasePreview
    from git_visualizer.domain.models.operation import GitOperationKind,GitOperationState,RebaseStep

    git=Mock()
    service=BranchService(lambda _:git)
    preview=RebasePreview(current="topic",current_oid=A,onto="main",onto_oid=B,base_oid="c"*40)
    service.prepare_rebase=Mock(return_value=preview)
    step=RebaseStep(backend="merge",branch="topic",onto=B,original_head=A,commit=A)
    service._operation_service.get_snapshot=Mock(return_value=SimpleNamespace(
        state=GitOperationState(kind=GitOperationKind.REBASE,rebase=step,conflicted_paths=())))
    err=GitCommandError(1,command=("git","rebase"),stdout="",stderr="unclassified")
    git.rebase_onto.side_effect=err
    with pytest.raises(GitCommandError) as caught:
        service.start_rebase(SimpleNamespace(path=Path(".")),preview)
    assert caught.value is err
    git.rebase_onto.assert_called_once()


def test_exact_rebase_argv_and_invalid_oid():
    runner = Mock()
    git = GitRepository(runner,Path("."))
    with pytest.raises(ValueError):
        git.rebase_onto(onto_oid="HEAD", timeout=7)
    runner.run.assert_not_called()
    git.rebase_onto(onto_oid=B, timeout=7)
    assert runner.run.call_args.args[0] == ["-c","rebase.autoStash=false","-c","rebase.updateRefs=false",
        "-c","rebase.rebaseMerges=false","-c","core.editor=true","rebase","--no-autostash",B]
    assert runner.run.call_args.kwargs["timeout"]==7


@pytest.mark.parametrize("ref", ["main","refs/remotes/origin/main","refs/heads/","refs/heads/a\x00b",
                                  "refs/heads/-x","refs/heads/../bad","refs/heads/branch@{1}"])
def test_invalid_ref_before_git(ref):
    with pytest.raises(ValueError):
        BranchService(lambda _:pytest.fail("Git called")).prepare_rebase(None,ref)


@pytest.mark.parametrize("code,out,error", [(0,A+"\n",None),(0,A+"\n"+B+"\n",GitOutputParseError),
                                            (1,"",None),(128,"",GitCommandError)])
def test_merge_base_status_and_protocol(code,out,error):
    run=Mock()
    run.run.return_value=SimpleNamespace(stdout=out,stderr="error",command=("git","merge-base"),returncode=code)
    git=GitRepository(run,Path("."))
    if error:
        with pytest.raises(error):
            git.rebase_merge_base(current_oid=A,onto_oid=B,timeout=3)
    else:
        assert git.rebase_merge_base(current_oid=A,onto_oid=B,timeout=3)==(A if code==0 else None)
    assert run.run.call_args.args[0]==["merge-base",A,B]
