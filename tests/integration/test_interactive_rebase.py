"""Real Git integration on disposable worktrees; no user repository writes."""
import os
from pathlib import Path

import pytest

from git_visualizer.domain.models.interactive_rebase import (
    InteractiveRebasePlan, ReplayAction, ReplayStep,
)
from git_visualizer.domain.models.operation import GitOperationKind
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from git_visualizer.infrastructure.git.interactive_rebase import InteractiveRebase
from git_visualizer.infrastructure.git.replay_receipt import Receipt


@pytest.fixture(autouse=True)
def private_storage(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-data"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "local-data"))


def commit(git, root, filename, content, subject):
    (root / filename).write_bytes(content)
    git(root, "add", "--", filename)
    git(root, "-c", "user.name=Replay Tester", "-c", "user.email=replay@example.test",
        "-c", "commit.gpgsign=false", "commit", "-q", "-m", subject)
    return git(root, "rev-parse", "HEAD").strip()


def configure(git, root):
    git(root, "config", "user.name", "Replay Tester")
    git(root, "config", "user.email", "replay@example.test")
    git(root, "config", "commit.gpgsign", "false")


def plan(preview, indices, drops=()):
    return InteractiveRebasePlan(preview=preview, steps=tuple(
        ReplayStep(oid=preview.rows[i].oid, action=ReplayAction.DROP if i in drops else ReplayAction.PICK)
        for i in indices))


@pytest.mark.parametrize("linked", [False, True])
def test_reorder_drop_and_foreign_ref(make_repo, git, tmp_path, linked):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    first = commit(git, root, "first", b"first\n", "First")
    second = commit(git, root, "second", b"second\n", "Second")
    third = commit(git, root, "third", b"third\n", "Third")
    git(root, "branch", "keep-old", third)
    target = root
    if linked:
        git(root, "branch", "topic")
        target = tmp_path / "тест replay"
        git(root, "worktree", "add", "-q", str(target), "topic")
    repo = GitRepository(GitRunner(), target)
    expected = repo.preview_interactive_rebase(base)
    assert [row.oid for row in expected.rows] == [first, second, third]
    before = (root / ".git" / "config").read_bytes()
    repo.start_interactive_rebase(plan(expected, [1, 0, 2], drops=[2]))
    assert git(target, "log", "-2", "--format=%s").splitlines() == ["First", "Second"]
    assert (target / "first").read_bytes().startswith(b"first")
    assert (target / "second").read_bytes().startswith(b"second")
    assert not (target / "third").exists()
    assert git(root, "rev-parse", "keep-old").strip() == third
    assert (root / ".git" / "config").read_bytes() == before
    assert git(target, "status", "--porcelain") == ""
    assert Receipt(repo.get_repository_location()).read() is None


@pytest.mark.parametrize("action", ["continue", "skip", "abort"])
def test_conflict_after_restart(make_repo, git, action):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    a = commit(git, root, "file0.txt", b"one\n", "First")
    b = commit(git, root, "file0.txt", b"two\n", "Second")
    repo = GitRepository(GitRunner(), root)
    preview = repo.preview_interactive_rebase(base)
    repo.start_interactive_rebase(plan(preview, [1, 0]))
    # No in-memory ownership survives here.
    restarted = GitRepository(GitRunner(), root)
    state = restarted.get_operation_state(timeout=30)
    assert state.kind is GitOperationKind.REBASE and state.rebase.owned_plan
    assert state.rebase.commit == b
    assert state.conflicted_paths == ("file0.txt",)
    if action == "abort":
        restarted.abort_operation(kind=state.kind, timeout=120)
        assert git(root, "rev-parse", "HEAD").strip() == b
        assert git(root, "status", "--porcelain") == ""
    elif action == "skip":
        restarted.skip_operation(kind=state.kind, timeout=120)
        assert git(root, "log", "-1", "--format=%s").strip() == "First"
    else:
        (root / "file0.txt").write_bytes(b"two\n")
        restarted.stage_conflict_paths(paths=("file0.txt",), timeout=120)
        try:
            restarted.continue_operation(kind=state.kind, timeout=120)
        except Exception:
            state = restarted.get_operation_state(timeout=30)
            assert state.kind is GitOperationKind.REBASE and state.rebase.commit == a
            (root / "file0.txt").write_bytes(b"one\n")
            restarted.stage_conflict_paths(paths=("file0.txt",), timeout=120)
            restarted.continue_operation(kind=state.kind, timeout=120)
    assert restarted.get_operation_state(timeout=30) is None
    assert Receipt(restarted.get_repository_location()).read() is None


def test_stale_preview_and_hook_refusal(make_repo, git):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    commit(git, root, "one", b"one", "One")
    head = commit(git, root, "two", b"two", "Two")
    repo = GitRepository(GitRunner(), root)
    p = repo.preview_interactive_rebase(base)
    hook = root / ".git" / "hooks" / "post-rewrite"
    hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    with pytest.raises(GitLocalReadUnavailable):
        repo.start_interactive_rebase(plan(p, [1, 0]))
    assert git(root, "rev-parse", "HEAD").strip() == head
    assert Receipt(repo.get_repository_location()).read() is None
    hook.unlink()
    commit(git, root, "three", b"three", "Three")
    with pytest.raises(GitLocalReadUnavailable):
        repo.start_interactive_rebase(plan(p, [1, 0]))


def test_ignored_collision(make_repo, git):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    commit(git, root, "collision", b"tracked", "Add file")
    git(root, "rm", "--", "collision")
    git(root, "commit", "-q", "-m", "Remove file")
    commit(git, root, ".gitignore", b"collision\n", "Ignore path")
    (root / "collision").write_bytes(b"private ignored bytes")
    repo = GitRepository(GitRunner(), root)
    with pytest.raises(GitLocalReadUnavailable, match="obstructs"):
        repo.preview_interactive_rebase(base)
    assert (root / "collision").read_bytes() == b"private ignored bytes"


def test_original_empty_commit_and_literal_message(make_repo, git):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    git(root, "commit", "--allow-empty", "-q", "-m", "Empty")
    commit(git, root, "x", b"x", "# literal")
    repo = GitRepository(GitRunner(), root)
    p = repo.preview_interactive_rebase(base)
    repo.start_interactive_rebase(plan(p, [1, 0]))
    assert git(root, "log", "-2", "--format=%s").splitlines() == ["Empty", "# literal"]


def test_publish_preview_only(make_repo, git):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    h = commit(git, root, "one", b"one", "One")
    git(root, "update-ref", "refs/remotes/origin/main", h)
    repo = GitRepository(GitRunner(), root)
    p = repo.preview_interactive_rebase(base)
    assert p.published
    assert git(root, "rev-parse", "HEAD").strip() == h
    assert Receipt(repo.get_repository_location()).read() is None



def test_100_and_101_commit_preview_is_read_only(make_repo, git):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    parts = []
    for i in range(1, 102):
        message = f"Step {i}\n"
        parent = base if i == 1 else f":{i-1}"
        parts.append(f"commit refs/heads/long\nmark :{i}\ncommitter Replay Tester <replay@example.test> 1700000000 +0000\ndata {len(message)}\n{message}\nfrom {parent}\n\n")
    git(root, "fast-import", "--quiet", stdin="".join(parts))
    git(root, "checkout", "-q", "long")
    first = git(root, "rev-list", "--reverse", base+"..HEAD").splitlines()[0]
    repo = GitRepository(GitRunner(), root)
    before = ((root/".git"/"index").read_bytes(), (root/".git"/"config").read_bytes(), git(root,"show-ref"))
    with pytest.raises(GitLocalReadUnavailable, match="100"):
        repo.preview_interactive_rebase(base)
    p = repo.preview_interactive_rebase(first)
    assert len(p.rows) == 100
    plan(p, [1, 0, *range(2, 100)]).validate()
    assert before == ((root/".git"/"index").read_bytes(), (root/".git"/"config").read_bytes(),git(root,"show-ref"))
    assert Receipt(repo.get_repository_location()).read() is None


def test_external_reordered_all_pick_is_read_only(make_repo, git, tmp_path):
    import shlex
    import sys
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    commit(git, root, "file0.txt", b"one\n", "One")
    head = commit(git, root, "file0.txt", b"two\n", "Two")
    script = tmp_path / "reorder only.py"
    script.write_text(
        "from pathlib import Path\nimport sys\np=Path(sys.argv[1])\n"
        "lines=p.read_bytes().splitlines()\n"
        "p.write_bytes(b'\\n'.join(reversed([x for x in lines if x.startswith(b'pick ')]))+b'\\n')\n",
        encoding="utf-8")
    command = " ".join(shlex.quote(x) for x in (Path(sys.executable).as_posix(), "-I", script.as_posix()))
    result = GitRunner().run(["-c", "core.abbrev=40", "rebase", "-i", base], cwd=root,
        check=False, _environment={**os.environ, "GIT_SEQUENCE_EDITOR": command})
    assert result.returncode == 1
    state = GitRepository(GitRunner(), root).get_operation_state(timeout=30)
    assert state.kind in (GitOperationKind.UNKNOWN, GitOperationKind.UNSUPPORTED)
    assert not state.is_supported
    git(root, "rebase", "--abort")
    assert git(root, "rev-parse", "HEAD").strip() == head


def test_tampered_owned_todo_is_read_only(make_repo, git):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    commit(git, root, "file0.txt", b"one\n", "One")
    commit(git, root, "file0.txt", b"two\n", "Two")
    repo = GitRepository(GitRunner(), root)
    repo.start_interactive_rebase(plan(repo.preview_interactive_rebase(base), [1, 0]))
    todo = root / ".git" / "rebase-merge" / "git-rebase-todo"
    old = todo.read_bytes()
    todo.write_bytes(old+b"exec true\n")
    state = GitRepository(GitRunner(), root).get_operation_state(timeout=30)
    assert not state.is_supported
    with pytest.raises(GitLocalReadUnavailable):
        repo.continue_operation(kind=GitOperationKind.REBASE, timeout=120)
    assert todo.read_bytes() == old+b"exec true\n"
    todo.write_bytes(old)
    repo.abort_operation(kind=GitOperationKind.REBASE, timeout=120)


def test_nonstandard_raw_message_requires_explicit_drop(make_repo, git):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    tree = git(root, "rev-parse", "HEAD^{tree}").strip()
    raw = (f"tree {tree}\nparent {base}\nauthor Tester <tester@example.test> 1700000000 +0000\n"
           "committer Tester <tester@example.test> 1700000000 +0000\n\n\n# literal\n")
    unsafe = git(root, "hash-object", "-t", "commit", "-w", "--stdin", stdin=raw).strip()
    git(root, "update-ref", "refs/heads/main", unsafe)
    head = commit(git, root, "new", b"new", "Normal")
    repo = GitRepository(GitRunner(), root)
    preview = repo.preview_interactive_rebase(base)
    assert [r.message_safe for r in preview.rows] == [False, True]
    with pytest.raises(ValueError, match="message"):
        repo.start_interactive_rebase(plan(preview, [1, 0]))
    assert git(root, "rev-parse", "HEAD").strip() == head
    repo.start_interactive_rebase(plan(preview, [0, 1], drops=[0]))
    assert git(root, "log", "-1", "--format=%s").strip() == "Normal"
    assert git(root, "rev-list", "--count", base+"..HEAD").strip() == "1"


def test_late_owned_confirmation_rejects_changed_bytes(make_repo, git, monkeypatch):
    from types import SimpleNamespace
    from git_visualizer.application.services.operation_service import GitOperationService
    from git_visualizer.application.errors import OperationNotAvailableError
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    commit(git, root, "file0.txt", b"one\n", "One")
    commit(git, root, "file0.txt", b"two\n", "Two")
    runner = GitRunner()
    port = GitRepository(runner, root)
    port.start_interactive_rebase(plan(port.preview_interactive_rebase(base), [1, 0]))
    service = GitOperationService(lambda path: GitRepository(runner, path))
    repository = SimpleNamespace(path=root)
    snapshot = service.get_snapshot(repository)
    assert snapshot.state.rebase.owned_plan and snapshot.owned_evidence.worktree is not None
    target = root / "file0.txt"
    old = target.read_bytes()
    stamp = target.stat()
    real = InteractiveRebase.guard_step
    changed = bytes([ord('!')]) + old[1:]
    def race(self, *args, **kwargs):
        value = real(self, *args, **kwargs)
        target.write_bytes(changed)
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        return value
    monkeypatch.setattr(InteractiveRebase, "guard_step", race)
    with pytest.raises(OperationNotAvailableError):
        service.skip_operation(repository, expected_kind=GitOperationKind.REBASE, expected_snapshot=snapshot)
    assert target.read_bytes() == changed
    assert port.get_operation_state(timeout=30).rebase.commit == snapshot.state.rebase.commit
    monkeypatch.setattr(InteractiveRebase, "guard_step", real)
    port.abort_operation(kind=GitOperationKind.REBASE, timeout=120)


def test_lost_owned_receipt_cannot_fallback_to_ordinary_rebase(make_repo, git, monkeypatch):
    from types import SimpleNamespace
    from git_visualizer.application.services.operation_service import GitOperationService
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    commit(git, root, "file0.txt", b"one\n", "One")
    commit(git, root, "file0.txt", b"two\n", "Two")
    runner = GitRunner()
    port = GitRepository(runner, root)
    port.start_interactive_rebase(plan(port.preview_interactive_rebase(base), [1, 0]))
    service = GitOperationService(lambda path: GitRepository(runner, path))
    repository = SimpleNamespace(path=root)
    snapshot = service.get_snapshot(repository)
    head = git(root, "rev-parse", "HEAD").strip()
    real = GitRepository._active_owned_replay
    def lose(self):
        owned = real(self)
        receipt = owned._receipt()
        receipt.remove(receipt.read())
        return None
    monkeypatch.setattr(GitRepository, "_active_owned_replay", lose)
    with pytest.raises(GitLocalReadUnavailable):
        service.skip_operation(repository, expected_kind=GitOperationKind.REBASE, expected_snapshot=snapshot)
    assert git(root, "rev-parse", "HEAD").strip() == head
    assert not port.get_operation_state(timeout=30).is_supported
    git(root, "rebase", "--abort")


def test_timeout_after_native_completion_is_not_replayed(make_repo, git):
    import subprocess
    from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    commit(git, root, "one", b"one", "One")
    commit(git, root, "two", b"two", "Two")
    calls = []
    def timed(command, **kwargs):
        result = GitRunner._run_process(command, **kwargs)
        if "rebase" in command and "-i" in command:
            calls.append(1)
            assert result.returncode == 0
            raise subprocess.TimeoutExpired(command, timeout=kwargs["timeout"])
        return result
    repo = GitRepository(GitRunner(process_runner=timed), root)
    p = repo.preview_interactive_rebase(base)
    with pytest.raises(GitTimeoutError):
        repo.start_interactive_rebase(plan(p, [1, 0]))
    assert calls == [1]
    assert git(root, "log", "-2", "--format=%s").splitlines() == ["One", "Two"]
    assert Receipt(repo.get_repository_location()).read() is None
