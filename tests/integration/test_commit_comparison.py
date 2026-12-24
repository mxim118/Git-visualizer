"""Integration-тесты сравнения двух коммитов на реальном Git (FR-DIFF-09/10)."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest

from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import Commit, Repository
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner

Git = Callable[..., str]
MakeRepo = Callable[..., Path]

GIT_223_ENV = "GIT_223_EXECUTABLE"
NOW = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)


def make_factory(*, git_executable: str = "git"):
    runner = GitRunner(git_executable=git_executable, default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return factory


def load_repository(
    path: Path, *, git_executable: str = "git"
) -> tuple[Repository, tuple[Commit, ...], DiffService]:
    factory = make_factory(git_executable=git_executable)
    repository = RepositoryService(factory).open_repository(path)
    commits = HistoryService(factory).get_history(repository).commits
    return repository, commits, DiffService(factory)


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


def commit_index(git: Git, path: Path, message: str) -> str:
    """Коммит только индекса: нужно для type change, где рабочая копия не совпадает."""
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", message,
    )
    return git(path, "rev-parse", "HEAD").strip()


def by_subject(commits: tuple[Commit, ...], subject: str) -> Commit:
    return next(commit for commit in commits if commit.subject == subject)


def snapshot(git: Git, repo: Path) -> tuple[str, str, str, str]:
    """HEAD, refs, index и состояние рабочей директории — для read-only проверки."""
    return (
        git(repo, "rev-parse", "--verify", "-q", "HEAD").strip(),
        git(repo, "for-each-ref", "--format=%(refname) %(objectname)").strip(),
        git(repo, "ls-files", "-s").strip(),
        git(repo, "status", "--porcelain").strip(),
    )


def files_by_path(comparison) -> dict[str, object]:
    return {file.change.path: file for file in comparison.files}


# --- базовые направления и типы коммитов ---


def test_adjacent_commits_compare_in_both_directions(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("comparison-adjacent", commits=1)
    (path / "file0.txt").write_text("1\n", encoding="utf-8")
    (path / "new.txt").write_text("new\n", encoding="utf-8")
    commit_all(git, path, "second")

    repository, commits, service = load_repository(path)
    base = by_subject(commits, "commit 0")
    target = by_subject(commits, "second")
    before = snapshot(git, path)

    forward = service.compare_commits(repository, base, target)
    files = files_by_path(forward)
    assert files["file0.txt"].additions == 1
    assert files["file0.txt"].deletions == 1
    assert files["new.txt"].change.change_type is FileChangeType.ADDED
    assert files["new.txt"].additions == 1
    assert files["new.txt"].deletions == 0
    assert forward.summary.changed_files == 2
    assert forward.summary.additions == 2
    assert forward.summary.deletions == 1
    assert forward.summary.binary_files == 0

    forward_diff = service.get_comparison_diff(
        repository, base, target, files["file0.txt"].change
    )
    assert forward_diff.base_commit_hash == base.hash
    assert "-0" in forward_diff.text
    assert "+1" in forward_diff.text

    reverse = service.compare_commits(repository, target, base)
    reverse_files = files_by_path(reverse)
    assert reverse_files["new.txt"].change.change_type is FileChangeType.DELETED
    assert reverse_files["new.txt"].additions == 0
    assert reverse_files["new.txt"].deletions == 1
    reverse_diff = service.get_comparison_diff(
        repository, target, base, reverse_files["file0.txt"].change
    )
    assert reverse_diff.base_commit_hash == target.hash
    assert "-1" in reverse_diff.text
    assert "+0" in reverse_diff.text
    assert snapshot(git, path) == before


def test_unrelated_ancestry_commits_are_compared(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("comparison-unrelated", commits=1)
    git(path, "switch", "-c", "side")
    (path / "side.txt").write_text("side\n", encoding="utf-8")
    commit_all(git, path, "side change")
    git(path, "switch", "main")
    (path / "main.txt").write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main change")

    repository, commits, service = load_repository(path)
    side = by_subject(commits, "side change")
    main = by_subject(commits, "main change")
    assert side.hash not in main.parent_hashes
    assert main.hash not in side.parent_hashes

    comparison = service.compare_commits(repository, side, main)
    files = files_by_path(comparison)
    assert files["side.txt"].change.change_type is FileChangeType.DELETED
    assert files["main.txt"].change.change_type is FileChangeType.ADDED
    assert comparison.summary.changed_files == 2


def test_root_commit_is_a_normal_tree_on_either_side(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("comparison-root", commits=2)
    repository, commits, service = load_repository(path)
    root = by_subject(commits, "commit 0")
    latest = by_subject(commits, "commit 1")
    assert root.is_root

    root_first = service.compare_commits(repository, root, latest)
    files = files_by_path(root_first)
    assert files["file1.txt"].change.change_type is FileChangeType.ADDED
    root_diff = service.get_comparison_diff(
        repository, root, latest, files["file1.txt"].change
    )
    assert root_diff.base_commit_hash == root.hash
    assert "+1" in root_diff.text

    root_last = service.compare_commits(repository, latest, root)
    reverse_files = files_by_path(root_last)
    assert reverse_files["file1.txt"].change.change_type is FileChangeType.DELETED
    assert reverse_files["file1.txt"].additions == 0
    assert reverse_files["file1.txt"].deletions == 1


def test_merge_commit_compares_with_each_parent(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("comparison-merge", commits=1)
    git(path, "switch", "-c", "feature")
    (path / "feature.txt").write_text("feature\n", encoding="utf-8")
    commit_all(git, path, "feature change")
    git(path, "switch", "main")
    (path / "main.txt").write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main change")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "merge", "--no-ff", "-m", "merge feature", "feature",
    )

    repository, commits, service = load_repository(path)
    merge = by_subject(commits, "merge feature")
    assert merge.is_merge
    first_parent, second_parent = merge.parent_hashes

    from_first = service.compare_commits(
        repository, by_subject(commits, "main change"), merge
    )
    assert "feature.txt" in files_by_path(from_first)
    assert (
        files_by_path(from_first)["feature.txt"].change.change_type
        is FileChangeType.ADDED
    )

    from_second = service.compare_commits(
        repository, by_subject(commits, "feature change"), merge
    )
    assert "main.txt" in files_by_path(from_second)
    reverse = service.compare_commits(
        repository, merge, by_subject(commits, "main change")
    )
    assert (
        files_by_path(reverse)["feature.txt"].change.change_type
        is FileChangeType.DELETED
    )
    assert first_parent == by_subject(commits, "main change").hash
    assert second_parent == by_subject(commits, "feature change").hash


def test_equal_trees_of_empty_commits_give_empty_comparison(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("comparison-empty-trees", commits=1)
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "--allow-empty", "-m", "empty one",
    )
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "--allow-empty", "-m", "empty two",
    )

    repository, commits, service = load_repository(path)
    first = by_subject(commits, "empty one")
    second = by_subject(commits, "empty two")

    comparison = service.compare_commits(repository, first, second)

    assert comparison.files == ()
    assert comparison.summary.changed_files == 0
    assert comparison.summary.additions == 0
    assert comparison.summary.deletions == 0
    assert comparison.summary.binary_files == 0


def test_compare_commit_with_itself_raises_value_error(
    make_repo: MakeRepo,
) -> None:
    path = make_repo("comparison-self", commits=1)
    repository, commits, service = load_repository(path)
    commit = commits[0]
    file_change = service.get_commit_files(repository, commit)[0]

    with pytest.raises(ValueError):
        service.compare_commits(repository, commit, commit)
    with pytest.raises(ValueError):
        service.get_comparison_diff(repository, commit, commit, file_change)


# --- статусы, бинарность и нестандартные пути ---


def test_all_supported_statuses_and_binary_counts(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("comparison-statuses", commits=1)
    for name, content in (
        ("keep.txt", "keep\n"),
        ("old.txt", "rename content\n"),
        ("source.txt", "copy content\n"),
        ("typed.txt", "typed\n"),
    ):
        (path / name).write_text(content, encoding="utf-8")
    base_hash = commit_all(git, path, "prepare statuses")

    (path / "file0.txt").write_text("modified\n", encoding="utf-8")
    (path / "keep.txt").unlink()
    git(path, "mv", "--", "old.txt", "new.txt")
    (path / "copy.txt").write_text("copy content\n", encoding="utf-8")
    (path / "image.bin").write_bytes(b"\x00\x01\x02")
    git(path, "add", "--", "file0.txt", "new.txt", "copy.txt", "image.bin")
    git(path, "rm", "-q", "--", "keep.txt")
    git(path, "rm", "-q", "--cached", "typed.txt")
    git(path, "update-index", "--add", "--cacheinfo", f"160000,{base_hash},typed.txt")
    commit_index(git, path, "statuses")

    repository, commits, service = load_repository(path)
    base = by_subject(commits, "prepare statuses")
    target = by_subject(commits, "statuses")
    before = snapshot(git, path)

    comparison = service.compare_commits(repository, base, target)
    files = files_by_path(comparison)

    assert files["file0.txt"].change.change_type is FileChangeType.MODIFIED
    assert files["keep.txt"].change.change_type is FileChangeType.DELETED
    assert files["new.txt"].change.change_type is FileChangeType.RENAMED
    assert files["new.txt"].change.old_path == "old.txt"
    assert files["copy.txt"].change.change_type is FileChangeType.COPIED
    assert files["copy.txt"].change.old_path == "source.txt"
    assert files["typed.txt"].change.change_type is FileChangeType.TYPE_CHANGED
    assert files["image.bin"].change.change_type is FileChangeType.ADDED
    assert files["image.bin"].additions is None
    assert files["image.bin"].deletions is None
    assert comparison.summary.binary_files == 1
    assert comparison.summary.changed_files == 6
    assert comparison.summary.additions >= 0
    assert comparison.summary.deletions >= 0

    rename_diff = service.get_comparison_diff(
        repository, base, target, files["new.txt"].change
    )
    assert rename_diff.base_commit_hash == base.hash
    assert "rename from old.txt" in rename_diff.text
    assert "rename to new.txt" in rename_diff.text

    copy_diff = service.get_comparison_diff(
        repository, base, target, files["copy.txt"].change
    )
    assert copy_diff.base_commit_hash == base.hash
    # v0.6.0 §84.4: C100 is a copy, not a synthetic addition.
    assert "copy from source.txt" in copy_diff.text
    assert "copy to copy.txt" in copy_diff.text
    assert "+copy content" not in copy_diff.text
    assert copy_diff.side_by_side.reason == "no_hunks"

    binary_diff = service.get_comparison_diff(
        repository, base, target, files["image.bin"].change
    )
    assert binary_diff.is_binary is True
    assert binary_diff.text == ""

    assert snapshot(git, path) == before


def test_unusual_paths_are_kept_whole_and_pathspec_is_literal(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("comparison-unusual-paths", commits=1)
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    (path / "b.txt").write_text("b\n", encoding="utf-8")
    commit_all(git, path, "prepare literal")

    repository, commits, service = load_repository(path)
    base = by_subject(commits, "prepare literal")
    unusual = (
        "файл с пробелом.txt",
        "with\ttab.txt",
        "with\nnewline.txt",
        "-leading-dash.txt",
        "[ab].txt",
    )
    # Windows не разрешает табуляцию и перевод строки в имени файла, а Git for
    # Windows не принимает такие пути и в индексе. Дерево собирается через
    # ``mktree -z`` — так проверяется реальный вывод Git для путей, пришедших
    # из другого репозитория.
    blob = git(path, "hash-object", "-w", "--stdin", stdin="content\n").strip()
    entries = git(path, "ls-tree", "-z", base.hash)
    entries += "".join(f"100644 blob {blob}\t{name}\0" for name in unusual)
    tree = git(path, "mktree", "-z", stdin=entries).strip()
    target_hash = git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "commit-tree",
        tree,
        "-p",
        base.hash,
        "-m",
        "unusual names",
    ).strip()
    target = Commit(
        hash=target_hash,
        short_hash=target_hash[:7],
        parent_hashes=(base.hash,),
        author_name="Test",
        author_email="test@example.com",
        authored_at=NOW,
        committer_name="Test",
        committer_email="test@example.com",
        committed_at=NOW,
        subject="unusual names",
        body="",
    )

    comparison = service.compare_commits(repository, base, target)
    files = files_by_path(comparison)
    assert set(files) == set(unusual)
    for name in unusual:
        assert files[name].change.change_type is FileChangeType.ADDED
        assert files[name].additions == 1
        assert files[name].deletions == 0

    bracket = service.get_comparison_diff(
        repository, base, target, files["[ab].txt"].change
    )
    assert "+content" in bracket.text
    assert "diff --git a/a.txt b/a.txt" not in bracket.text
    assert "diff --git a/b.txt b/b.txt" not in bracket.text

    for name in ("with\ttab.txt", "with\nnewline.txt", "-leading-dash.txt"):
        diff = service.get_comparison_diff(
            repository, base, target, files[name].change
        )
        assert "+content" in diff.text


def test_truncated_comparison_diff_uses_existing_limit(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("comparison-truncated", commits=1)
    (path / "file0.txt").write_text(
        "\n".join(f"line {number}" for number in range(100)) + "\n",
        encoding="utf-8",
    )
    commit_all(git, path, "long change")

    repository, commits, _ = load_repository(path)
    base = by_subject(commits, "commit 0")
    target = by_subject(commits, "long change")
    service = DiffService(make_factory(), max_diff_chars=80)

    comparison = service.compare_commits(repository, base, target)
    diff = service.get_comparison_diff(
        repository, base, target, comparison.files[0].change
    )

    assert diff.is_truncated is True
    assert 0 < len(diff.text) <= 80
    assert diff.base_commit_hash == base.hash


# --- совместимость с Git 2.23 ---


def _git_223_executable() -> str:
    executable = os.environ.get(GIT_223_ENV)
    if not executable:
        pytest.skip(
            f"{GIT_223_ENV} is not set: portable Git 2.23 is unavailable"
        )
    if not Path(executable).is_file():
        pytest.skip(f"{GIT_223_ENV} points to a missing executable: {executable}")
    return executable


def test_git_223_supports_comparison_arguments(
    make_repo: MakeRepo, git: Git
) -> None:
    """Все новые аргументы сравнения работают на минимальном Git 2.23."""
    executable = _git_223_executable()
    path = make_repo("comparison-git223", commits=1)
    (path / "source.txt").write_text("copy content\n", encoding="utf-8")
    (path / "old.txt").write_text("rename content\n", encoding="utf-8")
    commit_all(git, path, "prepare 223")
    (path / "old.txt").unlink()
    (path / "new.txt").write_text("rename content\n", encoding="utf-8")
    (path / "copy.txt").write_text("copy content\n", encoding="utf-8")
    (path / "image.bin").write_bytes(b"\x00\x01")
    commit_all(git, path, "changes 223")

    # История читается обычным Git: проверяется именно вызов сравнения на 2.23.
    repository, commits, _ = load_repository(path)
    base = by_subject(commits, "prepare 223")
    target = by_subject(commits, "changes 223")
    service = DiffService(make_factory(git_executable=executable))

    comparison = service.compare_commits(repository, base, target)
    files = files_by_path(comparison)
    assert files["new.txt"].change.change_type is FileChangeType.RENAMED
    assert files["copy.txt"].change.change_type is FileChangeType.COPIED
    assert files["image.bin"].additions is None
    assert comparison.summary.binary_files == 1

    diff = service.get_comparison_diff(
        repository, base, target, files["new.txt"].change
    )
    assert "rename from old.txt" in diff.text
    assert "rename to new.txt" in diff.text
    assert diff.base_commit_hash == base.hash
