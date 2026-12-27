"""FR-GITOPS-04: conservative classification and exact command boundaries."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from git_visualizer.application.services.operation_service import GitOperationService, GitOperationSnapshot
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import ChangedFile
from git_visualizer.domain.models.operation import GitOperationKind as Kind, GitOperationState
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError
from git_visualizer.infrastructure.git.git_repository import (
    GitRepository, _classify_operation_markers, build_operation_abort_arguments,
    build_operation_continue_arguments, build_operation_skip_arguments,
)
from git_visualizer.infrastructure.git.git_runner import GitRunner

STEP, ONTO, ORIGINAL = "1" * 40, "2" * 40, "3" * 40
NAMES = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD",
         "rebase-merge", "rebase-apply", "BISECT_LOG", "sequencer")


def marker_fixture(root, backend="rebase-merge"):
    paths = {name: root / name for name in NAMES}
    folder = paths[backend]
    folder.mkdir()
    data = {"head-name": "refs/heads/topic/ветка", "onto": ONTO, "orig-head": ORIGINAL}
    if backend == "rebase-merge":
        data.update({"interactive": "", "done": f"pick {STEP} edit is a subject, not a command",
                     "git-rebase-todo": "# comment\npick 9876543 another subject",
                     "stopped-sha": STEP[:7], "msgnum": "1", "end": "2"})
    else:
        data.update({"rebasing": "", "original-commit": STEP, "next": "1", "last": "2"})
    for key, value in data.items():
        (folder / key).write_bytes((value + "\n").encode())
    paths["REBASE_HEAD"].write_text(STEP + "\n", encoding="ascii")
    return paths, folder


@pytest.mark.parametrize("backend", ["rebase-merge", "rebase-apply"])
@pytest.mark.parametrize("cherry,expected", [(None, Kind.REBASE), (STEP, Kind.REBASE), (ONTO, Kind.UNKNOWN)])
def test_backend_and_companion_cherry(tmp_path, backend, cherry, expected):
    paths, _ = marker_fixture(tmp_path, backend)
    if cherry is not None:
        paths["CHERRY_PICK_HEAD"].write_text(cherry, encoding="ascii")
    state = _classify_operation_markers(paths)
    assert state.kind is expected
    if expected is Kind.REBASE:
        assert (state.rebase.branch, state.rebase.number, state.rebase.total) == ("topic/ветка", 1, 2)
        assert state.rebase.commit == STEP and state.rebase.backend == backend


@pytest.mark.parametrize("name,value,expected", [
    ("done", "edit 1111111 subject", Kind.UNSUPPORTED),
    ("git-rebase-todo", "exec ignored", Kind.UNSUPPORTED),
    ("git-rebase-todo", "squash 9876543 title", Kind.UNSUPPORTED),
    ("git-rebase-todo", "unknown 9876543", Kind.UNKNOWN),
    ("orig-head", "123", Kind.UNKNOWN), ("stopped-sha", "4567", Kind.UNKNOWN),
    ("head-name", "refs/remotes/origin/example", Kind.UNKNOWN),
    ("head-name", "detached HEAD", Kind.UNSUPPORTED),
    ("msgnum", "3", Kind.UNKNOWN), ("end", None, Kind.UNKNOWN),
    ("done", None, Kind.UNKNOWN), ("head-name", None, Kind.UNKNOWN),
    ("autostash", ORIGINAL, Kind.UNSUPPORTED),
])
def test_bad_or_interactive_metadata(tmp_path, name, value, expected):
    paths, folder = marker_fixture(tmp_path)
    if value is None:
        (folder / name).unlink()
    else:
        (folder / name).write_bytes(value.encode())
    state = _classify_operation_markers(paths)
    assert state.kind is expected and not state.is_supported


@pytest.mark.parametrize("name", ["rebase-apply", "sequencer", "MERGE_HEAD", "REVERT_HEAD", "BISECT_LOG"])
def test_conflicting_markers(tmp_path, name):
    paths, _ = marker_fixture(tmp_path)
    if name in ("rebase-apply", "sequencer"):
        paths[name].mkdir()
    else:
        paths[name].write_text(STEP)
    assert _classify_operation_markers(paths).kind is Kind.UNKNOWN


def test_rebase_head_alone_am_and_missing_counters(tmp_path):
    paths = {name: tmp_path / name for name in NAMES}
    paths["REBASE_HEAD"].write_text(STEP)
    assert _classify_operation_markers(paths).kind is Kind.UNKNOWN
    paths["REBASE_HEAD"].unlink()
    folder = paths["rebase-apply"]
    folder.mkdir()
    (folder / "applying").touch()
    assert _classify_operation_markers(paths).reason == "am-in-progress"
    (folder / "rebasing").touch()
    assert _classify_operation_markers(paths).kind is Kind.UNKNOWN
    root = tmp_path / "other"
    root.mkdir()
    paths, folder = marker_fixture(root)
    (folder / "msgnum").unlink()
    (folder / "end").unlink()
    assert _classify_operation_markers(paths).rebase.number is None
    (folder / "onto").unlink()
    (folder / "onto").mkdir()
    assert _classify_operation_markers(paths).kind is Kind.UNKNOWN


def test_marker_commands_each_own_result_bounded_timeout_and_literal_path(tmp_path, monkeypatch):
    repo = GitRepository(GitRunner(), tmp_path)
    calls = []

    def run(args, *, timeout):
        calls.append((tuple(args), timeout))
        return SimpleNamespace(stdout="relative \n dir/" + args[-1] + " \n", command=args)
    monkeypatch.setattr(repo, "_run", run)
    paths = repo._read_operation_markers(timeout=120)
    from git_visualizer.infrastructure.git.bisect_markers import BISECT_MARKERS
    direct = set(NAMES) | {"BISECT_START"}
    assert set(paths) == direct | BISECT_MARKERS
    assert len(calls) == 1 + len(direct)
    batch, timeout = calls[0]
    assert batch[0] == "rev-parse" and set(batch[2::2]) == direct and timeout == 30
    assert all(args == ("rev-parse", "--git-path", args[-1]) and t == 30 for args, t in calls[1:])
    assert all(paths[name] == tmp_path / "relative \n dir" / (name + " ") for name in direct)
    assert all(paths[name] == tmp_path / "relative \n dir" / name for name in BISECT_MARKERS-direct)
    monkeypatch.setattr(repo, "_run", lambda *a, **k: SimpleNamespace(stdout="invalid\ufffd\n", command=()))
    with pytest.raises(GitOutputParseError):
        repo._read_operation_markers(timeout=30)
    assert repo.get_operation_state(timeout=30).kind is Kind.UNKNOWN


def test_exact_rebase_argv_and_no_shell():
    assert build_operation_continue_arguments(Kind.REBASE) == ["-c", "core.editor=true", "rebase", "--continue"]
    assert build_operation_skip_arguments(Kind.REBASE) == ["rebase", "--skip"]
    assert build_operation_abort_arguments(Kind.REBASE) == ["rebase", "--abort"]


@pytest.mark.parametrize("changes,can,reason", [
    ((), False, "no-staged-changes"),
    ((ChangedFile(path="a", staged_change=FileChangeType.MODIFIED), ChangedFile(path="b", is_untracked=True)), True, None),
    ((ChangedFile(path="a", staged_change=FileChangeType.MODIFIED, unstaged_change=FileChangeType.MODIFIED),), False, "unstaged-tracked"),
    ((ChangedFile(path="a", is_conflicted=True),), False, "unmerged-conflicts"),
])
def test_rebase_capabilities_are_specific_to_this_snapshot(tmp_path, changes, can, reason):
    paths, _ = marker_fixture(tmp_path)
    result = GitOperationService._with_capabilities(_classify_operation_markers(paths), changes)
    assert result.can_continue is can and result.reason == reason
    assert result.can_skip and result.can_abort

def test_rebase_without_proven_step_cannot_expose_controls():
    state = GitOperationState(kind=Kind.REBASE)
    assert not state.is_supported
    checked = GitOperationService._with_capabilities(state, ())
    assert not (checked.can_abort or checked.can_skip or checked.can_continue)

@pytest.mark.parametrize("number,total,expected", [(1, 3, False), (2, 3, False), (3, 3, True), (3, 4, False)])
def test_only_forward_step_of_same_sequence_counts_as_next_conflict(tmp_path, number, total, expected):
    paths, _ = marker_fixture(tmp_path)
    state = _classify_operation_markers(paths)
    state = replace(state, rebase=replace(state.rebase, number=2, total=3))
    successor = replace(state, conflicted_paths=("a",),
                        rebase=replace(state.rebase, commit=ONTO, number=number, total=total))
    after = GitOperationSnapshot(changes=(), state=successor)
    assert GitOperationService._next_conflict(state, after) is expected
