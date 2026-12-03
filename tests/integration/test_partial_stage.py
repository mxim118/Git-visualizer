"""Integration-тесты Partial Stage/Unstage на реальном Git (R020-IT-17–22).

Каждый тест работает во временном репозитории и проверяет три инварианта:
меняется только index, рабочий файл остаётся байт-в-байт прежним, а выбранный
hunk применяется ровно один. ``--reject``, ``--3way`` и fallback на Stage всего
файла не используются.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    PartialDiffStaleError,
    PartialStageUnsupportedError,
)
from git_visualizer.application.services.changes_service import (
    ChangesService,
    PartialStageResult,
)
from git_visualizer.application.services.diff_service import DEFAULT_MAX_DIFF_CHARS
from git_visualizer.application.services.patch_builder import build_partial_patch
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.enums import DiffSource, FileChangeType, PatchDirection
from git_visualizer.domain.models import ChangedFile, Repository
from git_visualizer.domain.models.diff import (
    UNSUPPORTED_BINARY,
    UNSUPPORTED_DELETED,
    UNSUPPORTED_RENAME_OR_COPY,
    UNSUPPORTED_TRUNCATED,
    UNSUPPORTED_UNBORN,
    UNSUPPORTED_UNMERGED,
    UNSUPPORTED_UNTRACKED,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitErrorKind
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner

Git = Callable[..., str]
MakeRepo = Callable[..., Path]


def make_factory():
    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return factory


def load_repository(
    path: Path, *, max_diff_chars: int = DEFAULT_MAX_DIFF_CHARS
) -> tuple[Repository, ChangesService]:
    factory = make_factory()
    repository = RepositoryService(factory).open_repository(path)
    return repository, ChangesService(factory, max_diff_chars=max_diff_chars)


def commit_all(git: Git, path: Path, message: str) -> None:
    git(path, "add", "-A")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", message,
    )


def changed_file(
    service: ChangesService, repository: Repository, path: str
) -> ChangedFile:
    return next(
        change for change in service.get_status(repository) if change.path == path
    )


def two_hunk_file(path: Path) -> bytes:
    """Файл из 20 строк; изменения на строках 2 и 17 дают два hunks."""
    base_lines = [f"line {number}" for number in range(1, 21)]
    base = "\n".join(base_lines) + "\n"
    (path / "file0.txt").write_text(base, encoding="utf-8", newline="\n")
    return base.encode()


def modify_two_hunks(path: Path) -> bytes:
    base_lines = [f"line {number}" for number in range(1, 21)]
    base_lines[1] = "line 2 changed"
    base_lines[16] = "line 17 changed"
    content = "\n".join(base_lines) + "\n"
    (path / "file0.txt").write_text(content, encoding="utf-8", newline="\n")
    return content.encode()


def cached_diff(git: Git, path: Path) -> str:
    return git(path, "diff", "--cached", "--", "file0.txt")


def unstaged_diff(git: Git, path: Path) -> str:
    return git(path, "diff", "--", "file0.txt")


def stage_index(git: Git, path: Path) -> str:
    return git(path, "show", ":file0.txt")


def test_stage_one_hunk_of_two_keeps_second_hunk_unstaged(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-stage-two-hunks", commits=1)
    two_hunk_file(path)
    commit_all(git, path, "base")
    worktree_before = modify_two_hunks(path)
    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)
    partial = diff.partial
    assert partial is not None and partial.is_supported_for_partial
    assert len(partial.hunks) == 2

    result = service.stage_hunk(
        repository,
        change,
        hunk_index=0,
        source_fingerprint=partial.source_fingerprint,
    )

    assert isinstance(result, PartialStageResult)
    assert result.direction is PatchDirection.STAGE
    assert (path / "file0.txt").read_bytes() == worktree_before
    staged = cached_diff(git, path)
    unstaged = unstaged_diff(git, path)
    assert "+line 2 changed" in staged
    assert "+line 17 changed" not in staged
    assert "+line 17 changed" in unstaged
    assert "+line 2 changed" not in unstaged
    assert stage_index(git, path).splitlines()[1] == "line 2 changed"
    assert stage_index(git, path).splitlines()[16] == "line 17"

    after = changed_file(service, repository, "file0.txt")
    assert after.staged_change is FileChangeType.MODIFIED
    assert after.unstaged_change is FileChangeType.MODIFIED
    assert result.staged_diff is not None
    assert result.unstaged_diff is not None
    assert result.changes == service.get_status(repository)


def test_stage_second_hunk_after_first_leaves_clean_worktree(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-stage-both-hunks", commits=1)
    two_hunk_file(path)
    commit_all(git, path, "base")
    worktree_before = modify_two_hunks(path)
    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)
    assert diff.partial is not None

    first = service.stage_hunk(
        repository,
        change,
        hunk_index=0,
        source_fingerprint=diff.partial.source_fingerprint,
    )
    remaining = first.unstaged_diff
    assert remaining is not None and remaining.partial is not None
    change = changed_file(service, repository, "file0.txt")

    second = service.stage_hunk(
        repository,
        change,
        hunk_index=0,
        source_fingerprint=remaining.partial.source_fingerprint,
    )

    assert (path / "file0.txt").read_bytes() == worktree_before
    assert "+line 2 changed" in cached_diff(git, path)
    assert "+line 17 changed" in cached_diff(git, path)
    assert unstaged_diff(git, path) == ""
    assert second.unstaged_diff is None
    after = changed_file(service, repository, "file0.txt")
    assert after.staged_change is FileChangeType.MODIFIED
    assert after.unstaged_change is None


def test_partial_unstage_one_hunk_keeps_worktree_and_other_hunk_staged(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-unstage-one-hunk", commits=1)
    two_hunk_file(path)
    commit_all(git, path, "base")
    worktree_before = modify_two_hunks(path)
    git(path, "add", "--", "file0.txt")
    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    assert change.staged_change is FileChangeType.MODIFIED
    diff = service.get_partial_file_diff(repository, change, staged=True)
    assert diff.partial is not None
    assert len(diff.partial.hunks) == 2

    result = service.unstage_hunk(
        repository,
        change,
        hunk_index=1,
        source_fingerprint=diff.partial.source_fingerprint,
    )

    assert result.direction is PatchDirection.UNSTAGE
    assert (path / "file0.txt").read_bytes() == worktree_before
    staged = cached_diff(git, path)
    unstaged = unstaged_diff(git, path)
    assert "+line 2 changed" in staged
    assert "+line 17 changed" not in staged
    assert "+line 17 changed" in unstaged
    assert "+line 2 changed" not in unstaged
    after = changed_file(service, repository, "file0.txt")
    assert after.staged_change is FileChangeType.MODIFIED
    assert after.unstaged_change is FileChangeType.MODIFIED
    assert result.unstaged_diff is not None
    assert result.staged_diff is not None


def test_partial_unstage_can_clear_index_completely(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-unstage-all-hunks", commits=1)
    two_hunk_file(path)
    commit_all(git, path, "base")
    worktree_before = modify_two_hunks(path)
    git(path, "add", "--", "file0.txt")
    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=True)
    assert diff.partial is not None

    first = service.unstage_hunk(
        repository,
        change,
        hunk_index=0,
        source_fingerprint=diff.partial.source_fingerprint,
    )
    assert first.staged_diff is not None
    change = changed_file(service, repository, "file0.txt")
    second = service.unstage_hunk(
        repository,
        change,
        hunk_index=0,
        source_fingerprint=first.staged_diff.partial.source_fingerprint,
    )

    assert (path / "file0.txt").read_bytes() == worktree_before
    assert cached_diff(git, path) == ""
    assert "+line 2 changed" in unstaged_diff(git, path)
    assert "+line 17 changed" in unstaged_diff(git, path)
    assert second.staged_diff is None
    after = changed_file(service, repository, "file0.txt")
    assert after.staged_change is None
    assert after.unstaged_change is FileChangeType.MODIFIED


def test_stale_fingerprint_is_rejected_without_touching_index(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-stale-fingerprint", commits=1)
    two_hunk_file(path)
    commit_all(git, path, "base")
    modify_two_hunks(path)
    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)
    assert diff.partial is not None
    old_fingerprint = diff.partial.source_fingerprint
    worktree_after_edit = (path / "file0.txt").read_bytes()

    # Файл изменили после того, как пользователь выбрал hunk.
    (path / "file0.txt").write_text(
        "\n".join(f"line {number}" for number in range(1, 21)) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (path / "file0.txt").write_text(
        "one more edit\n", encoding="utf-8", newline="\n"
    )
    before_index = stage_index(git, path)

    with pytest.raises(PartialDiffStaleError):
        service.stage_hunk(
            repository,
            change,
            hunk_index=0,
            source_fingerprint=old_fingerprint,
        )

    assert stage_index(git, path) == before_index
    assert cached_diff(git, path) == ""
    assert (path / "file0.txt").read_bytes() == b"one more edit\n"
    assert worktree_after_edit != (path / "file0.txt").read_bytes()


def test_check_failure_from_real_git_is_context_mismatch(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-check-failure", commits=1)
    two_hunk_file(path)
    commit_all(git, path, "base")
    modify_two_hunks(path)
    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)
    assert diff.partial is not None
    patch = build_partial_patch(diff.partial, [0])
    # Index уже содержит другое содержимое: patch из снимка не подходит.
    (path / "file0.txt").write_text(
        "completely different\n", encoding="utf-8", newline="\n"
    )
    git(path, "add", "--", "file0.txt")
    index_before = stage_index(git, path)

    repository_git = make_factory()(path)
    with pytest.raises(GitCommandError) as raised:
        repository_git.apply_patch_to_index(
            patch.patch_text, reverse=False, check=True
        )

    assert raised.value.kind is GitErrorKind.PATCH_CONTEXT_MISMATCH
    assert stage_index(git, path) == index_before


def test_malformed_patch_is_invalid_and_index_untouched(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-invalid-patch", commits=1)
    git_repository = make_factory()(path)
    before = stage_index(git, path)

    with pytest.raises(GitCommandError) as raised:
        git_repository.apply_patch_to_index(
            "not a patch\n", reverse=False, check=True
        )

    assert raised.value.kind is GitErrorKind.PATCH_INVALID
    assert stage_index(git, path) == before


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("binary", UNSUPPORTED_BINARY),
        ("untracked", UNSUPPORTED_UNTRACKED),
        ("deleted", UNSUPPORTED_DELETED),
    ],
)
def test_unsupported_unstaged_states_disable_partial_stage(
    make_repo: MakeRepo, git: Git, kind: str, reason: str
) -> None:
    path = make_repo(f"partial-unsupported-{kind}", commits=1)
    if kind == "binary":
        binary = path / "image.bin"
        binary.write_bytes(b"\x00\x01\x02")
        commit_all(git, path, "binary base")
        binary.write_bytes(b"\x00\x09\x02")
        target = "image.bin"
    elif kind == "untracked":
        (path / "new file.txt").write_text("new\n", encoding="utf-8")
        target = "new file.txt"
        (path / "new file.txt").write_text("new\n", encoding="utf-8")
    else:
        (path / "file0.txt").unlink()
        target = "file0.txt"
    repository, service = load_repository(path)
    change = changed_file(service, repository, target)
    index_before = git(path, "diff", "--cached", "--name-only")

    with pytest.raises(PartialStageUnsupportedError) as raised:
        service.stage_hunk(
            repository,
            change,
            hunk_index=0,
            source_fingerprint="any",
        )

    assert raised.value.reason == reason
    assert git(path, "diff", "--cached", "--name-only") == index_before


def test_conflicted_file_disables_partial_stage(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-conflict", commits=0)
    file = path / "conflict.txt"
    file.write_text("base\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "switch", "-q", "-c", "feature")
    file.write_text("feature\n", encoding="utf-8")
    commit_all(git, path, "feature")
    git(path, "switch", "-q", "main")
    file.write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main")
    with pytest.raises(GitCommandError):
        git(
            path,
            "-c", "user.name=Test",
            "-c", "user.email=test@example.com",
            "-c", "commit.gpgsign=false",
            "merge", "feature",
        )
    repository, service = load_repository(path)
    change = changed_file(service, repository, "conflict.txt")
    assert change.is_conflicted

    with pytest.raises(PartialStageUnsupportedError) as raised:
        service.stage_hunk(
            repository, change, hunk_index=0, source_fingerprint="any"
        )

    assert raised.value.reason == UNSUPPORTED_UNMERGED
    assert "<<<<<<<" in file.read_text(encoding="utf-8")


def test_staged_rename_disables_partial_unstage(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-rename", commits=1)
    git(path, "mv", "--", "file0.txt", "renamed file.txt")
    repository, service = load_repository(path)
    change = changed_file(service, repository, "renamed file.txt")
    assert change.old_path == "file0.txt"

    with pytest.raises(PartialStageUnsupportedError) as raised:
        service.unstage_hunk(
            repository, change, hunk_index=0, source_fingerprint="any"
        )

    assert raised.value.reason == UNSUPPORTED_RENAME_OR_COPY
    assert git(path, "diff", "--cached", "--name-status").startswith("R")


def test_unborn_repository_keeps_partial_unstage_disabled_and_full_unstage_works(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-unborn", commits=0)
    file = path / "первый файл.txt"
    file.write_text("content\n", encoding="utf-8")
    git(path, "add", "--", file.name)
    repository, service = load_repository(path)
    change = changed_file(service, repository, file.name)
    assert repository.is_unborn
    assert change.staged_change is FileChangeType.ADDED

    with pytest.raises(PartialStageUnsupportedError) as raised:
        service.unstage_hunk(
            repository, change, hunk_index=0, source_fingerprint="any"
        )

    assert raised.value.reason == UNSUPPORTED_UNBORN
    assert (
        git(
            path,
            "-c", "core.quotePath=false",
            "diff", "--cached", "--name-only",
        ).strip()
        == file.name
    )

    service.unstage_file(repository, change)

    after = changed_file(service, repository, file.name)
    assert after.is_untracked
    assert after.staged_change is None
    assert file.read_text(encoding="utf-8") == "content\n"


def test_truncated_diff_at_default_limit_disables_partial_stage(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-truncated-default", commits=1)
    base = "\n".join(f"line {number} " + "x" * 120 for number in range(1, 1500))
    (path / "file0.txt").write_text(base + "\n", encoding="utf-8", newline="\n")
    commit_all(git, path, "long base")
    (path / "file0.txt").write_text(
        base.replace("line", "changed") + "\n",
        encoding="utf-8",
        newline="\n",
    )
    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)

    assert diff.is_truncated is True
    assert len(diff.text) <= DEFAULT_MAX_DIFF_CHARS
    assert diff.partial is not None
    assert diff.partial.unsupported_reason == UNSUPPORTED_TRUNCATED
    with pytest.raises(PartialStageUnsupportedError) as raised:
        service.stage_hunk(
            repository, change, hunk_index=0, source_fingerprint="any"
        )
    assert raised.value.reason == UNSUPPORTED_TRUNCATED
    assert cached_diff(git, path) == ""


def test_stage_hunk_when_file_has_staged_and_unstaged_changes(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-staged-and-unstaged", commits=1)
    two_hunk_file(path)
    commit_all(git, path, "base")
    lines = [f"line {number}" for number in range(1, 21)]
    lines[1] = "line 2 staged"
    (path / "file0.txt").write_text(
        "\n".join(lines) + "\n", encoding="utf-8", newline="\n"
    )
    git(path, "add", "--", "file0.txt")
    lines[16] = "line 17 unstaged"
    (path / "file0.txt").write_text(
        "\n".join(lines) + "\n", encoding="utf-8", newline="\n"
    )
    worktree_before = (path / "file0.txt").read_bytes()
    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    assert change.staged_change is FileChangeType.MODIFIED
    assert change.unstaged_change is FileChangeType.MODIFIED
    unstaged = service.get_partial_file_diff(repository, change, staged=False)
    assert unstaged.partial is not None
    assert len(unstaged.partial.hunks) == 1

    result = service.stage_hunk(
        repository,
        change,
        hunk_index=0,
        source_fingerprint=unstaged.partial.source_fingerprint,
    )

    assert (path / "file0.txt").read_bytes() == worktree_before
    staged = cached_diff(git, path)
    assert "+line 2 staged" in staged
    assert "+line 17 unstaged" in staged
    assert unstaged_diff(git, path) == ""
    assert result.staged_diff is not None
    assert result.unstaged_diff is None

    # Частичный Unstage возвращает один из двух staged hunks в рабочую секцию.
    change = changed_file(service, repository, "file0.txt")
    staged_diff = service.get_partial_file_diff(repository, change, staged=True)
    assert staged_diff.partial is not None
    assert len(staged_diff.partial.hunks) == 2
    unstage_result = service.unstage_hunk(
        repository,
        change,
        hunk_index=1,
        source_fingerprint=staged_diff.partial.source_fingerprint,
    )
    assert (path / "file0.txt").read_bytes() == worktree_before
    assert "+line 2 staged" in cached_diff(git, path)
    assert "+line 17 unstaged" not in cached_diff(git, path)
    assert "+line 17 unstaged" in unstaged_diff(git, path)
    assert unstage_result.staged_diff is not None
    assert unstage_result.unstaged_diff is not None


def test_partial_stage_keeps_other_file_bytes_unchanged(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-index-only", commits=1)
    other = path / "other.txt"
    other.write_text("other base\n", encoding="utf-8")
    commit_all(git, path, "other")
    two_hunk_file(path)
    commit_all(git, path, "base")
    modify_two_hunks(path)
    other_before = other.read_bytes()
    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)
    assert diff.partial is not None

    service.stage_hunk(
        repository,
        change,
        hunk_index=0,
        source_fingerprint=diff.partial.source_fingerprint,
    )

    assert other.read_bytes() == other_before
    assert unstaged_diff(git, path)
    assert git(path, "status", "--porcelain=v1", "--", "other.txt") == ""
