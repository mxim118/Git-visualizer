"""Integration-тесты структурированного diff и patch builder на реальном Git.

Тесты только читают diff и строят patch в памяти: ``git apply`` не вызывается,
index и рабочая директория временного репозитория после проверок не меняются.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from git_visualizer.application.services.changes_service import ChangesService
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
    UNSUPPORTED_UNMERGED,
    UNSUPPORTED_UNTRACKED,
    compute_source_fingerprint,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError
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


def commit_all(git: Git, path: Path, message: str) -> str:
    git(path, "add", "-A")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", message,
    )
    return git(path, "rev-parse", "HEAD").strip()


def changed_file(
    service: ChangesService, repository: Repository, path: str
) -> ChangedFile:
    return next(
        change for change in service.get_status(repository) if change.path == path
    )


def read_full_diff(git: Git, path: Path, file_path: str, *, staged: bool) -> str:
    arguments = ["-c", "core.quotePath=false", "--literal-pathspecs", "diff"]
    if staged:
        arguments.append("--cached")
    arguments += [
        "--no-ext-diff",
        "--no-color",
        "--no-textconv",
        "--no-renames",
        "--unified=3",
        "--",
        file_path,
    ]
    return git(path, *arguments)


def test_unstaged_multiple_hunks_build_patch_for_one_hunk(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-multi", commits=1)
    base_lines = [f"line {number}" for number in range(1, 21)]
    (path / "file0.txt").write_text(
        "\n".join(base_lines) + "\n", encoding="utf-8", newline="\n"
    )
    commit_all(git, path, "base")

    changed_lines = list(base_lines)
    changed_lines[1] = "line 2 changed"
    changed_lines[16] = "line 17 changed"
    (path / "file0.txt").write_text(
        "\n".join(changed_lines) + "\n", encoding="utf-8", newline="\n"
    )

    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)

    assert diff.text
    partial = diff.partial
    assert partial is not None
    assert partial.is_supported_for_partial is True
    assert partial.source is DiffSource.UNSTAGED
    assert len(partial.hunks) == 2
    assert partial.source_fingerprint == compute_source_fingerprint(
        path="file0.txt", source=DiffSource.UNSTAGED, text=diff.text
    )

    first = partial.hunks[0]
    assert any(line.content == "line 2 changed" for line in first.lines)
    assert all("line 17 changed" not in line.content for line in first.lines)

    status_before = git(path, "status", "--porcelain=v1")
    worktree_before = (path / "file0.txt").read_bytes()
    patch = build_partial_patch(partial, [0])

    assert patch.direction is PatchDirection.STAGE
    assert patch.path == "file0.txt"
    assert patch.patch_text.startswith(partial.header_lines[0] + "\n")
    assert [
        line for line in patch.patch_text.split("\n") if line.startswith("@@")
    ] == [first.header]
    assert "+line 2 changed" in patch.patch_text
    assert "+line 17 changed" not in patch.patch_text
    assert git(path, "status", "--porcelain=v1") == status_before
    assert (path / "file0.txt").read_bytes() == worktree_before
    assert git(path, "diff", "--cached", "--name-only") == ""


def test_partial_diff_preserves_file_headers_and_hunk_context(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-headers", commits=1)
    (path / "file0.txt").write_text(
        "one\ntwo\nthree\n", encoding="utf-8", newline="\n"
    )
    commit_all(git, path, "base")
    (path / "file0.txt").write_text(
        "one\nTWO\nthree\n", encoding="utf-8", newline="\n"
    )

    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)

    partial = diff.partial
    assert partial is not None
    assert partial.header_lines[0].startswith("diff --git a/file0.txt b/file0.txt")
    assert "--- a/file0.txt" in partial.header_lines
    assert "+++ b/file0.txt" in partial.header_lines

    hunk = partial.hunks[0]
    assert hunk.header.startswith("@@ -1,3 +1,3 @@")
    assert [line.content for line in hunk.lines] == [
        "one",
        "two",
        "TWO",
        "three",
    ]
    assert [line.kind.value for line in hunk.lines] == [
        "context",
        "deletion",
        "addition",
        "context",
    ]

    patch = build_partial_patch(partial, [0])
    assert patch.patch_text.startswith("\n".join(partial.header_lines) + "\n")
    assert hunk.header in patch.patch_text
    assert " one\n-two\n+TWO\n three\n" in patch.patch_text


def test_staged_and_unstaged_diff_are_independent(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-two-sections", commits=1)
    (path / "file0.txt").write_text(
        "staged\n", encoding="utf-8", newline="\n"
    )
    git(path, "add", "--", "file0.txt")
    (path / "file0.txt").write_text(
        "unstaged\n", encoding="utf-8", newline="\n"
    )

    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    assert change.staged_change is FileChangeType.MODIFIED
    assert change.unstaged_change is FileChangeType.MODIFIED

    staged_diff = service.get_partial_file_diff(repository, change, staged=True)
    unstaged_diff = service.get_partial_file_diff(repository, change, staged=False)

    assert staged_diff.partial is not None
    assert unstaged_diff.partial is not None
    assert staged_diff.partial.source is DiffSource.STAGED
    assert unstaged_diff.partial.source is DiffSource.UNSTAGED
    assert staged_diff.partial.source_fingerprint != (
        unstaged_diff.partial.source_fingerprint
    )

    staged_patch = build_partial_patch(staged_diff.partial, [0])
    unstaged_patch = build_partial_patch(unstaged_diff.partial, [0])
    assert staged_patch.direction is PatchDirection.UNSTAGE
    assert unstaged_patch.direction is PatchDirection.STAGE
    assert "+staged" in staged_patch.patch_text
    assert "+unstaged" in unstaged_patch.patch_text


def test_unicode_path_and_content_are_preserved(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-unicode", commits=1)
    relative = "папка/файл [1] (копия) & $x.txt"
    (path / "папка").mkdir()
    file_path = path / relative
    file_path.write_text(
        "старое значение\n", encoding="utf-8", newline="\n"
    )
    commit_all(git, path, "add unicode")
    file_path.write_text(
        "новое значение\n", encoding="utf-8", newline="\n"
    )

    repository, service = load_repository(path)
    change = changed_file(service, repository, relative)
    diff = service.get_partial_file_diff(repository, change, staged=False)

    partial = diff.partial
    assert partial is not None
    assert partial.is_supported_for_partial is True
    assert partial.path == relative
    assert "файл [1]" in diff.text
    assert any(
        line.content == "новое значение" for line in partial.hunks[0].lines
    )

    patch = build_partial_patch(partial, [0])
    assert "новое значение" in patch.patch_text
    assert "файл [1]" in patch.patch_text


def test_crlf_content_is_kept_in_lines_and_patch(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-crlf", commits=1)
    file_path = path / "file0.txt"
    file_path.write_bytes(b"line one\r\nline two\r\n")
    commit_all(git, path, "crlf base")
    file_path.write_bytes(b"line one\r\nline two changed\r\n")

    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)

    partial = diff.partial
    assert partial is not None
    contents = [line.content for line in partial.hunks[0].lines]
    assert "line two\r" in contents
    assert "line two changed\r" in contents

    patch = build_partial_patch(partial, [0])
    assert "-line two\r\n+line two changed\r\n" in patch.patch_text


def test_end_of_file_without_newline_marker_is_preserved(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-no-newline", commits=1)
    file_path = path / "file0.txt"
    file_path.write_bytes(b"old")
    commit_all(git, path, "no newline base")
    file_path.write_bytes(b"new")

    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)

    partial = diff.partial
    assert partial is not None
    assert "\\ No newline at end of file" in partial.hunks[0].raw_lines

    patch = build_partial_patch(partial, [0])
    assert "\\ No newline at end of file" in patch.patch_text
    assert patch.patch_text.endswith("\n")


def test_binary_file_disables_partial_mode(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-binary", commits=1)
    binary = path / "image.bin"
    binary.write_bytes(b"\x00\x01\x02")
    commit_all(git, path, "binary base")
    binary.write_bytes(b"\x00\x09\x02")

    repository, service = load_repository(path)
    change = changed_file(service, repository, "image.bin")
    diff = service.get_partial_file_diff(repository, change, staged=False)

    assert diff.is_binary is True
    assert diff.text == ""
    assert diff.partial is not None
    assert diff.partial.is_supported_for_partial is False
    assert diff.partial.unsupported_reason == UNSUPPORTED_BINARY


def test_untracked_file_reports_specific_reason(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-untracked", commits=1)
    (path / "new file.txt").write_text("new\n", encoding="utf-8")

    repository, service = load_repository(path)
    change = changed_file(service, repository, "new file.txt")
    assert change.is_untracked is True

    diff = service.get_partial_file_diff(repository, change, staged=False)

    assert diff.partial is not None
    assert diff.partial.is_supported_for_partial is False
    assert diff.partial.unsupported_reason == UNSUPPORTED_UNTRACKED


def test_unmerged_file_is_disabled_and_keeps_combined_text(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-unmerged", commits=1)
    git(path, "switch", "-c", "feature")
    (path / "file0.txt").write_text(
        "feature\n", encoding="utf-8", newline="\n"
    )
    commit_all(git, path, "feature change")

    git(path, "switch", "main")
    (path / "file0.txt").write_text(
        "main\n", encoding="utf-8", newline="\n"
    )
    commit_all(git, path, "main change")

    with pytest.raises(GitCommandError):
        git(
            path,
            "-c", "user.name=Test",
            "-c", "user.email=test@example.com",
            "-c", "commit.gpgsign=false",
            "merge", "feature",
        )

    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    assert change.is_conflicted is True

    diff = service.get_partial_file_diff(repository, change, staged=False)

    assert diff.partial is not None
    assert diff.partial.is_supported_for_partial is False
    assert diff.partial.unsupported_reason == UNSUPPORTED_UNMERGED
    assert diff.text


def test_deleted_file_is_disabled(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("partial-deleted", commits=1)
    (path / "file0.txt").unlink()

    repository, service = load_repository(path)
    change = changed_file(service, repository, "file0.txt")
    assert change.unstaged_change is FileChangeType.DELETED

    diff = service.get_partial_file_diff(repository, change, staged=False)

    assert diff.partial is not None
    assert diff.partial.unsupported_reason == UNSUPPORTED_DELETED


def test_renamed_file_is_disabled(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("partial-renamed", commits=1)
    git(path, "mv", "--", "file0.txt", "renamed file.txt")

    repository, service = load_repository(path)
    change = changed_file(service, repository, "renamed file.txt")
    assert change.old_path == "file0.txt"

    diff = service.get_partial_file_diff(repository, change, staged=True)

    assert diff.partial is not None
    assert diff.partial.unsupported_reason == UNSUPPORTED_RENAME_OR_COPY


def test_truncated_diff_disables_partial_mode_and_uses_full_fingerprint(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("partial-truncated", commits=1)
    base = "\n".join(f"line {number}" for number in range(200)) + "\n"
    (path / "file0.txt").write_text(
        base, encoding="utf-8", newline="\n"
    )
    commit_all(git, path, "long base")
    (path / "file0.txt").write_text(
        base.replace("line", "changed"), encoding="utf-8", newline="\n"
    )

    full_diff = read_full_diff(git, path, "file0.txt", staged=False)
    assert len(full_diff) > 120

    repository, service = load_repository(path, max_diff_chars=120)
    change = changed_file(service, repository, "file0.txt")
    diff = service.get_partial_file_diff(repository, change, staged=False)

    assert diff.is_truncated is True
    assert 0 < len(diff.text) <= 120
    assert diff.partial is not None
    assert diff.partial.is_supported_for_partial is False
    assert diff.partial.unsupported_reason == UNSUPPORTED_TRUNCATED
    assert diff.partial.hunks == ()
    assert diff.partial.source_fingerprint == compute_source_fingerprint(
        path="file0.txt", source=DiffSource.UNSTAGED, text=full_diff
    )
