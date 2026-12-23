"""FR-GITOPS-04 against Git, exclusively inside tmp_path; no external remotes."""

from pathlib import Path

import pytest

from git_visualizer.application.errors import OperationNotAvailableError, OperationWriteBlockedError
from git_visualizer.domain.models.operation import GitOperationKind as Kind
from git_visualizer.infrastructure.git.git_errors import GitCommandError

from .test_git_operations import commit_all, configure, open_repository


def git_path(git, path, what):
    return path / Path(git(path, "rev-parse", "--git-path", what).removesuffix("\n").removesuffix("\r"))


def evidence(path, git):
    return (git(path, "rev-parse", "HEAD"), git(path, "show-ref"),
            git_path(git, path, "HEAD").read_bytes(),
            git_path(git, path, "index").read_bytes(), git_path(git, path, "config").read_bytes(),
            tuple((p.name, p.read_bytes()) for p in sorted(path.iterdir()) if p.is_file() and p.name != ".git"))


@pytest.mark.parametrize("backend", ["merge", "apply"])
def test_both_backends_reopen_repeat_conflict_then_skip(stopped_rebase, git, backend, monkeypatch):
    path, _, names, original, onto = stopped_rebase(backend)
    repo, service = open_repository(path)
    before = evidence(path, git)
    one = service.get_snapshot(repo)
    assert one.state.kind is Kind.REBASE and one.state.rebase.backend == "rebase-" + backend
    assert one.state.rebase.branch == "topic" and one.state.rebase.number == 1
    assert one.state.conflicted_paths == (names[0],) and one.state.rebase.original_head == original
    repo2, new = open_repository(path)
    assert new.get_snapshot(repo2) == one
    with pytest.raises(OperationWriteBlockedError):
        new.ensure_writes_allowed(repo2)
    assert evidence(path, git) == before
    (path / names[0]).write_bytes(b"resolved-one\n")
    (path / "untouched-new").write_bytes(b"untracked\n")
    staged = service.mark_resolved(repo, names[0], expected_snapshot=one).snapshot
    assert staged.state.can_continue and staged.state.conflicted_paths == ()
    assert "untouched-new" not in git(path, "diff", "--cached", "--name-only")
    monkeypatch.setenv("GIT_EDITOR", "not-a-real-editor")
    two = service.continue_operation(repo, expected_snapshot=staged)
    assert two.state.kind is Kind.REBASE and two.state.rebase.number == 2
    assert two.state.conflicted_paths == (names[1],)
    with pytest.raises(OperationNotAvailableError):
        service.abort_operation(repo, expected_snapshot=staged)
    done = service.skip_operation(repo, expected_snapshot=two)
    assert done.state is None
    reopened, reader = open_repository(path)
    reader.ensure_writes_allowed(reopened)
    assert reader.get_snapshot(reopened).state is None
    assert git(path, "symbolic-ref", "--short", "HEAD").strip() == "topic"
    assert git(path, "rev-parse", "HEAD^").strip() == onto
    assert (path / names[0]).read_bytes().splitlines() == [b"resolved-one"]
    assert (path / names[1]).read_bytes().splitlines() == [b"upstream"]
    assert (path / "untouched-new").read_bytes() == b"untracked\n"


def test_linked_worktree_empty_step_skip_next_conflict_abort_restores_branch(stopped_rebase, git):
    path, parent, names, original, onto = stopped_rebase(linked=True)
    repo, service = open_repository(path)
    one = service.get_snapshot(repo)
    assert one.state.kind is Kind.REBASE
    host = evidence(parent, git)
    assert not (path / ".git").is_dir()
    assert git_path(git, path, "rebase-merge").parent != parent / ".git"
    (path / names[0]).write_bytes(b"upstream\n")
    resolved = service.mark_resolved(repo, names[0], expected_snapshot=one).snapshot
    assert resolved.state.reason == "no-staged-changes" and not resolved.state.can_continue
    with pytest.raises(OperationNotAvailableError):
        service.continue_operation(repo, expected_snapshot=resolved)
    two = service.skip_operation(repo, expected_snapshot=resolved)
    assert two.state.rebase.number == 2 and two.state.conflicted_paths == (names[1],)
    end = service.abort_operation(repo, expected_snapshot=two)
    assert end.state is None
    assert git(path, "rev-parse", "HEAD").strip() == original
    assert git(path, "symbolic-ref", "--short", "HEAD").strip() == "topic"
    assert git(parent, "rev-parse", "HEAD").strip() == onto
    assert evidence(parent, git) == host
    assert all((path / name).read_bytes().splitlines() == [b"topic"] for name in names)


def test_same_status_changed_bytes_or_index_demand_new_confirmation_and_lock_survives(stopped_rebase, git):
    path, _, names, _, _ = stopped_rebase()
    repo, service = open_repository(path)
    shown = service.get_snapshot(repo)
    with pytest.raises(OperationNotAvailableError, match="step-changed"):
        service.abort_operation(repo)
    first = path / names[0]
    first.write_bytes(b"edited externally\n")
    assert service.get_snapshot(repo).changes == shown.changes
    with pytest.raises(OperationNotAvailableError, match="step-changed"):
        service.abort_operation(repo, expected_snapshot=shown)
    staged = service.mark_resolved(repo, names[0], expected_snapshot=shown).snapshot
    first.write_bytes(b"second answer\n")
    dirty = service.get_snapshot(repo)
    assert dirty.state.reason == "unstaged-tracked"
    with pytest.raises(OperationNotAvailableError):
        service.continue_operation(repo, expected_snapshot=dirty)
    git(path, "--literal-pathspecs", "add", "--", names[0])
    now = service.get_snapshot(repo)
    assert now.changes == staged.changes and now.evidence.index != staged.evidence.index
    with pytest.raises(OperationNotAvailableError, match="step-changed"):
        service.continue_operation(repo, expected_snapshot=staged)
    lock = git_path(git, path, "index.lock")
    lock.write_bytes(b"other process")
    before = evidence(path, git)
    with pytest.raises(GitCommandError):
        service.abort_operation(repo, expected_snapshot=now)
    assert lock.read_bytes() == b"other process"
    assert service.get_snapshot(repo).state.kind is Kind.REBASE
    assert evidence(path, git) == before


def test_rebase_rename_delete_keeps_old_display_path_and_stages_only_actual_literal_path(make_repo, git):
    path = make_repo("rename-delete")
    configure(git, path)
    (path / "old.txt").write_bytes(b"original\n")
    (path / "newa.txt").write_bytes(b"do not stage me\n")
    commit_all(git, path, "base")
    git(path, "checkout", "-qb", "topic")
    git(path, "rm", "old.txt")
    commit_all(git, path, "topic deletes")
    git(path, "checkout", "-q", "main")
    name = "new[ab].txt"
    git(path, "mv", "old.txt", name)
    commit_all(git, path, "main renames")
    git(path, "checkout", "-q", "topic")
    with pytest.raises(GitCommandError):
        git(path, "rebase", "--merge", "main")
    repo, service = open_repository(path)
    shown = service.get_snapshot(repo)
    unmerged = [change for change in shown.changes if change.is_conflicted]
    assert [(change.old_path, change.path) for change in unmerged] == [("old.txt", name)]
    (path / "newa.txt").write_bytes(b"still external\n")
    (path / name).unlink()
    result = service.mark_resolved(repo, name, expected_snapshot=shown)
    assert result.resolved and result.snapshot.state.reason == "unstaged-tracked"
    assert git(path, "diff", "--cached", "--name-only").splitlines() == [name]
    assert (path / "newa.txt").read_bytes() == b"still external\n"


def test_external_am_not_rebase(make_repo, git):
    path = make_repo("am")
    configure(git, path)
    git(path, "checkout", "-qb", "patch")
    (path / "file0.txt").write_bytes(b"patch\n")
    commit_all(git, path, "patch")
    patch = git(path, "format-patch", "-1", "--stdout", "HEAD")
    git(path, "checkout", "-q", "main")
    (path / "file0.txt").write_bytes(b"main\n")
    commit_all(git, path, "main")
    with pytest.raises(GitCommandError):
        git(path, "am", "--3way", stdin=patch)
    repo, service = open_repository(path)
    shown = service.get_snapshot(repo)
    assert shown.state.kind is Kind.UNSUPPORTED and shown.state.reason == "am-in-progress"
    assert not any((shown.state.can_continue, shown.state.can_skip, shown.state.can_abort))
    before = evidence(path, git)
    with pytest.raises(OperationNotAvailableError):
        service.skip_operation(repo)
    assert evidence(path, git) == before

def test_lone_revision_is_not_operation_only_for_valid_attached_worktree(make_repo, git):
    path = make_repo("residual", commits=2)
    repo, service = open_repository(path)
    ref = git_path(git, path, "REBASE_HEAD")
    oid = git(path, "rev-parse", "HEAD^").strip()
    ref.write_text(oid + "\n", encoding="ascii")
    assert service.get_snapshot(repo).state is None and ref.read_text().strip() == oid
    ref.write_text("0" * 40, encoding="ascii")
    assert service.get_snapshot(repo).state.kind is Kind.UNKNOWN
    git(path, "checkout", "--detach", "-q", "HEAD")
    ref.write_text(oid + "\n", encoding="ascii")
    assert service.get_snapshot(repo).state.kind is Kind.UNKNOWN


def test_real_external_interactive_edit_is_not_actionable(make_repo, git, tmp_path, monkeypatch):
    import shlex
    import sys

    path = make_repo("external-edit", commits=2)
    configure(git, path)
    editor = tmp_path / "select_edit.py"
    editor.write_text(
        "from pathlib import Path\nimport sys\np=Path(sys.argv[1])\n"
        "p.write_bytes(p.read_bytes().replace(b'pick ', b'edit ', 1))\n", encoding="ascii",
    )
    monkeypatch.setenv("GIT_SEQUENCE_EDITOR",
                       shlex.quote(Path(sys.executable).as_posix()) + " " + shlex.quote(editor.as_posix()))
    git(path, "rebase", "-i", "HEAD~1")
    repo, service = open_repository(path)
    state = service.get_snapshot(repo).state
    assert state.kind is Kind.UNSUPPORTED and not state.can_abort and not state.can_continue
    with pytest.raises(OperationWriteBlockedError):
        service.ensure_writes_allowed(repo)

def test_skip_first_then_continue_last_finishes_on_topic(stopped_rebase, git):
    path, _, names, _, onto = stopped_rebase("merge")
    repo, service = open_repository(path)
    one = service.get_snapshot(repo)
    two = service.skip_operation(repo, expected_snapshot=one)
    assert two.state.conflicted_paths == (names[1],)
    (path / names[1]).write_bytes(b"final resolution\n")
    staged = service.mark_resolved(repo, names[1], expected_snapshot=two).snapshot
    assert service.continue_operation(repo, expected_snapshot=staged).state is None
    assert git(path, "symbolic-ref", "--short", "HEAD").strip() == "topic"
    assert git(path, "rev-parse", "HEAD^").strip() == onto
    assert git(path, "show", "HEAD:" + names[1]).splitlines() == ["final resolution"]
