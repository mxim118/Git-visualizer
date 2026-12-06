"""Integration-тесты истории одного файла на реальном Git (FR-HIST-10)."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import FileHistoryEntry, Repository
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.infrastructure.git.git_parser import new_history_separator
from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_file_history_arguments,
)
from git_visualizer.infrastructure.git.git_runner import GitRunner

Git = Callable[..., str]
MakeRepo = Callable[..., Path]

GIT_223_ENV = "GIT_223_EXECUTABLE"


def make_factory(*, git_executable: str = "git"):
    runner = GitRunner(git_executable=git_executable, default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return factory


def load_repository(
    path: Path, *, git_executable: str = "git"
) -> tuple[Repository, HistoryService, DiffService]:
    factory = make_factory(git_executable=git_executable)
    repository = RepositoryService(factory).open_repository(path)
    return repository, HistoryService(factory), DiffService(factory)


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


def head(git: Git, path: Path) -> str:
    return git(path, "rev-parse", "HEAD").strip()


def snapshot(git: Git, repo: Path) -> tuple[str, str, str, str]:
    """HEAD, refs, index и состояние рабочей директории — для read-only проверки."""
    return (
        git(repo, "rev-parse", "--verify", "-q", "HEAD").strip(),
        git(repo, "for-each-ref", "--format=%(refname) %(objectname)").strip(),
        git(repo, "ls-files", "-s").strip(),
        git(repo, "status", "--porcelain").strip(),
    )


def history(
    repository: Repository,
    service: HistoryService,
    start_hash: str,
    path: str,
    **kwargs,
):
    return service.get_file_history(
        repository, start_commit_hash=start_hash, path=path, **kwargs
    )


# --- создание, правки, удаление ---


def test_added_modified_and_deleted_file_history(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("fh-added-modified-deleted", commits=1)
    (path / "file0.txt").write_text("modified\n", encoding="utf-8")
    commit_all(git, path, "modify file0")
    (path / "file0.txt").unlink()
    deleted_hash = commit_all(git, path, "delete file0")
    repository, service, diff_service = load_repository(path)
    before = snapshot(git, path)

    page = history(repository, service, deleted_hash, "file0.txt")

    assert [entry.change_type for entry in page.entries] == [
        FileChangeType.DELETED,
        FileChangeType.MODIFIED,
        FileChangeType.ADDED,
    ]
    assert [entry.commit.subject for entry in page.entries] == [
        "delete file0",
        "modify file0",
        "commit 0",
    ]
    assert all(entry.path == "file0.txt" for entry in page.entries)
    assert page.has_more is False

    deleted = page.entries[0]
    deleted_diff = diff_service.get_file_diff(
        repository,
        deleted.commit,
        _file_change(deleted),
    )
    assert deleted_diff.base_commit_hash == deleted.commit.parent_hashes[0]
    assert "deleted file mode" in deleted_diff.text
    assert "-modified" in deleted_diff.text

    added = page.entries[-1]
    added_diff = diff_service.get_file_diff(
        repository, added.commit, _file_change(added)
    )
    assert added_diff.base_commit_hash is None, "root-коммит сравнивается с пустым деревом"
    assert "new file mode" in added_diff.text

    assert snapshot(git, path) == before


def test_history_of_a_new_file_started_from_its_commit(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("fh-new-file", commits=1)
    (path / "new.txt").write_text("new\n", encoding="utf-8")
    new_hash = commit_all(git, path, "add new file")
    repository, service, _ = load_repository(path)

    page = history(repository, service, new_hash, "new.txt")

    assert len(page.entries) == 1
    assert page.entries[0].change_type is FileChangeType.ADDED
    assert page.entries[0].path == "new.txt"


# --- переименования ---


def test_rename_chain_keeps_historical_paths(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("fh-rename-chain", commits=1)
    (path / "a.txt").write_text("content\n", encoding="utf-8")
    commit_all(git, path, "add a")
    git(path, "mv", "--", "a.txt", "b.txt")
    with_rename_1 = commit_all(git, path, "rename a to b")
    (path / "b.txt").write_text("changed\n", encoding="utf-8")
    commit_all(git, path, "edit b")
    git(path, "mv", "--", "b.txt", "c.txt")
    with_rename_2 = commit_all(git, path, "rename b to c")
    (path / "c.txt").write_text("changed again\n", encoding="utf-8")
    final_hash = commit_all(git, path, "edit c")
    repository, service, diff_service = load_repository(path)

    page = history(repository, service, final_hash, "c.txt")

    assert [(entry.commit.subject, entry.change_type, entry.path, entry.old_path) for entry in page.entries] == [
        ("edit c", FileChangeType.MODIFIED, "c.txt", None),
        ("rename b to c", FileChangeType.RENAMED, "c.txt", "b.txt"),
        ("edit b", FileChangeType.MODIFIED, "b.txt", None),
        ("rename a to b", FileChangeType.RENAMED, "b.txt", "a.txt"),
        ("add a", FileChangeType.ADDED, "a.txt", None),
    ]

    rename_entry = next(
        entry
        for entry in page.entries
        if entry.commit.subject == "rename a to b"
    )
    rename_diff = diff_service.get_file_diff(
        repository, rename_entry.commit, _file_change(rename_entry)
    )
    assert "rename from a.txt" in rename_diff.text
    assert "rename to b.txt" in rename_diff.text
    assert with_rename_1 and with_rename_2


def _file_change(entry: FileHistoryEntry):
    from git_visualizer.domain.models import FileChange

    return FileChange(
        path=entry.path,
        change_type=entry.change_type,
        old_path=entry.old_path,
    )


# --- merge-коммиты ---


def _two_line_merge_repo(make_repo: MakeRepo, git: Git, name: str) -> tuple[Path, str]:
    """Merge, изменения которого непусты относительно обоих родителей."""
    path = make_repo(name, commits=1)
    (path / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    base = commit_all(git, path, "prepare merge")
    git(path, "checkout", "-qb", "side", base)
    (path / "a.txt").write_text("SIDE\ntwo\nthree\n", encoding="utf-8")
    commit_all(git, path, "side edit first line")
    git(path, "checkout", "-q", "main")
    (path / "a.txt").write_text("one\ntwo\nMAIN\n", encoding="utf-8")
    commit_all(git, path, "main edit third line")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "merge", "-q", "--no-ff", "side", "-m", "merge side",
    )
    return path, head(git, path)


def test_merge_is_deduplicated_and_uses_the_first_parent_block(
    make_repo: MakeRepo, git: Git
) -> None:
    path, merge_hash = _two_line_merge_repo(make_repo, git, "fh-merge-both-sides")
    repository, service, diff_service = load_repository(path)
    before = snapshot(git, path)

    # Git печатает merge дважды (по разу на родителя): это и есть повод для -m.
    separator = new_history_separator()
    arguments = build_file_history_arguments(
        start_commit_hash=merge_hash,
        path="a.txt",
        max_count=10,
        separator=separator,
    )
    raw = git(path, *arguments)
    assert raw.count(merge_hash) == 2, "merge-коммит выводится по разу на родителя"

    page = history(repository, service, merge_hash, "a.txt")

    assert page.entries[0].commit.hash == merge_hash
    assert page.entries[0].change_type is FileChangeType.MODIFIED
    assert sum(1 for entry in page.entries if entry.commit.hash == merge_hash) == 1

    merge_entry = page.entries[0]
    first_parent = merge_entry.commit.parent_hashes[0]
    merge_diff = diff_service.get_file_diff(
        repository, merge_entry.commit, _file_change(merge_entry)
    )
    assert merge_diff.base_commit_hash == first_parent
    assert "-one" in merge_diff.text
    assert "+SIDE" in merge_diff.text
    assert snapshot(git, path) == before


def test_merge_with_change_only_from_the_second_parent_is_shown_via_first(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("fh-merge-second-side", commits=1)
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    base = commit_all(git, path, "prepare merge")
    git(path, "checkout", "-qb", "side", base)
    (path / "a.txt").write_text("side\n", encoding="utf-8")
    commit_all(git, path, "side edit a")
    git(path, "checkout", "-q", "main")
    (path / "b.txt").write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main add b")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "merge", "-q", "--no-ff", "side", "-m", "merge side",
    )
    merge_hash = head(git, path)
    repository, service, diff_service = load_repository(path)

    page = history(repository, service, merge_hash, "a.txt")

    merge_entries = [
        entry for entry in page.entries if entry.commit.hash == merge_hash
    ]
    assert len(merge_entries) == 1
    assert merge_entries[0].change_type is FileChangeType.MODIFIED
    diff = diff_service.get_file_diff(
        repository, merge_entries[0].commit, _file_change(merge_entries[0])
    )
    assert diff.base_commit_hash == merge_entries[0].commit.parent_hashes[0]
    assert "+side" in diff.text


def test_statusless_merge_entry_fallback_matches_path_and_old_path(
    make_repo: MakeRepo, git: Git
) -> None:
    """Fallback без pathspec: статус берётся из полного списка файлов коммита.

    Git 2.56.1 и 2.23.0 на проверенных сценариях не выдают записи без блока
    статуса при ``--follow -m`` (merge либо отсутствует, либо имеет блок), поэтому
    fallback проверяется прямым вызовом Infrastructure на реальном репозитории.
    """
    path = make_repo("fh-fallback", commits=1)
    (path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    base = commit_all(git, path, "prepare")
    git(path, "mv", "--", "a.txt", "b.txt")
    rename_hash = commit_all(git, path, "rename a to b")
    git(path, "checkout", "-qb", "side", base)
    (path / "a.txt").write_text("SIDE\ntwo\n", encoding="utf-8")
    commit_all(git, path, "side edit")
    git(path, "checkout", "-q", "main")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "merge", "-q", "--no-ff", "side", "-m", "merge side",
    )
    merge_hash = head(git, path)
    repository, _, _ = load_repository(path)
    repository_object = make_factory()(path)
    commits = HistoryService(make_factory()).get_history(repository).commits
    merge_commit = next(commit for commit in commits if commit.hash == merge_hash)
    rename_commit = next(
        commit for commit in commits if commit.hash == rename_hash
    )

    # Совпадение по path: merge менял b.txt относительно первого родителя.
    resolved = repository_object._resolve_file_history_change(
        FileHistoryEntry(commit=merge_commit, change_type=None, path="b.txt")
    )
    assert resolved.change_type is FileChangeType.MODIFIED
    assert resolved.path == "b.txt"

    # Совпадение по old_path: без pathspec Git сохраняет rename detection.
    resolved_rename = repository_object._resolve_file_history_change(
        FileHistoryEntry(commit=rename_commit, change_type=None, path="a.txt")
    )
    assert resolved_rename.change_type is FileChangeType.RENAMED
    assert resolved_rename.path == "b.txt"
    assert resolved_rename.old_path == "a.txt"

    # Нет совпадения — запись остаётся «изменением при слиянии».
    unresolved = repository_object._resolve_file_history_change(
        FileHistoryEntry(commit=merge_commit, change_type=None, path="other.txt")
    )
    assert unresolved.change_type is None
    assert unresolved.path == "other.txt"


# --- бинарность, обрезка и нестандартные пути ---


def test_binary_and_truncated_history_diffs(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("fh-binary", commits=1)
    (path / "image.bin").write_bytes(b"\x00\x01\x02")
    commit_all(git, path, "add binary")
    (path / "image.bin").write_bytes(b"\x00\x03\x04")
    commit_all(git, path, "edit binary")
    (path / "file0.txt").write_text(
        "\n".join(f"line {number}" for number in range(100)) + "\n",
        encoding="utf-8",
    )
    final_hash = commit_all(git, path, "long change")
    repository, service, _ = load_repository(path)
    truncating_diff = DiffService(make_factory(), max_diff_chars=80)

    binary_page = history(repository, service, final_hash, "image.bin")
    binary_entry = binary_page.entries[0]
    binary_diff = truncating_diff.get_file_diff(
        repository, binary_entry.commit, _file_change(binary_entry)
    )
    assert binary_diff.is_binary is True
    assert binary_diff.text == ""

    text_page = history(repository, service, final_hash, "file0.txt")
    text_entry = text_page.entries[0]
    truncated = truncating_diff.get_file_diff(
        repository, text_entry.commit, _file_change(text_entry)
    )
    assert truncated.is_truncated is True
    assert 0 < len(truncated.text) <= 80


def test_unusual_paths_are_kept_whole_and_pathspec_is_literal(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("fh-unusual-paths", commits=1)
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    (path / "b.txt").write_text("b\n", encoding="utf-8")
    base = commit_all(git, path, "prepare literal")
    unusual = (
        "файл с пробелом.txt",
        "with\ttab.txt",
        "with\nnewline.txt",
        "-leading-dash.txt",
        "[ab].txt",
    )
    blob = git(path, "hash-object", "-w", "--stdin", stdin="content\n").strip()
    entries = git(path, "ls-tree", "-z", base)
    entries += "".join(f"100644 blob {blob}\t{name}\0" for name in unusual)
    tree = git(path, "mktree", "-z", stdin=entries).strip()
    target_hash = git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "commit-tree",
        tree,
        "-p",
        base,
        "-m",
        "unusual names",
    ).strip()
    repository, service, diff_service = load_repository(path)

    for name in unusual:
        page = history(repository, service, target_hash, name)
        assert len(page.entries) == 1, name
        assert page.entries[0].change_type is FileChangeType.ADDED
        assert page.entries[0].path == name

    bracket = history(repository, service, target_hash, "[ab].txt")
    bracket_diff = diff_service.get_file_diff(
        repository, bracket.entries[0].commit, _file_change(bracket.entries[0])
    )
    assert "+content" in bracket_diff.text
    assert "diff --git a/a.txt b/a.txt" not in bracket_diff.text
    assert "diff --git a/b.txt b/b.txt" not in bracket_diff.text


# --- отсутствующий путь, пустая история и неполная история ---


def test_missing_path_returns_an_empty_page(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("fh-missing", commits=1)
    repository, service, _ = load_repository(path)

    page = history(repository, service, head(git, path), "no-such-file.txt")

    assert page.entries == ()
    assert page.has_more is False


def test_shallow_history_is_available_and_not_an_error(
    make_repo: MakeRepo, git: Git, tmp_path: Path
) -> None:
    source = make_repo("fh-shallow-source", commits=1)
    (source / "file0.txt").write_text("one\n", encoding="utf-8")
    commit_all(git, source, "first edit")
    (source / "file0.txt").write_text("two\n", encoding="utf-8")
    commit_all(git, source, "second edit")
    clone = tmp_path / "fh-shallow-clone"
    git(
        tmp_path,
        "clone", "-q", "--depth", "1", source.as_uri(), str(clone),
    )
    repository, service, _ = load_repository(clone)

    page = history(repository, service, head(git, clone), "file0.txt")

    assert len(page.entries) == 1
    # Родитель последнего коммита недоступен, поэтому Git видит его как root:
    # файл «добавлен», а не «изменён». Главное — история доступна без ошибки и
    # не пытается притвориться полной (has_more=False).
    assert page.entries[0].change_type is FileChangeType.ADDED
    assert page.entries[0].commit.subject == "second edit"
    assert page.has_more is False


# --- пагинация ---


def test_pagination_uses_cumulative_requests_without_duplicates(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("fh-pagination", commits=1)
    for number in range(102):
        (path / "file0.txt").write_text(f"edit {number}\n", encoding="utf-8")
        git(
            path,
            "-c", "user.name=Test",
            "-c", "user.email=test@example.com",
            "-c", "commit.gpgsign=false",
            "commit", "-q", "-a", "-m", f"edit {number}",
        )
    repository, service, _ = load_repository(path)
    start = head(git, path)

    first = history(repository, service, start, "file0.txt", limit=100, skip=0)
    second = history(repository, service, start, "file0.txt", limit=100, skip=100)
    everything = history(repository, service, start, "file0.txt", limit=1000)

    assert len(first.entries) == 100
    assert first.has_more is True
    assert len(second.entries) == 3
    assert second.has_more is False

    first_hashes = [entry.commit.hash for entry in first.entries]
    second_hashes = [entry.commit.hash for entry in second.entries]
    assert len(set(first_hashes)) == 100
    assert len(set(second_hashes)) == 3
    assert set(first_hashes) & set(second_hashes) == set()
    assert first_hashes + second_hashes == [
        entry.commit.hash for entry in everything.entries
    ]
    assert len(everything.entries) == 103


def test_timeout_is_reported_as_existing_git_timeout(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("fh-timeout", commits=1)
    repository, service, _ = load_repository(path)

    with pytest.raises(GitTimeoutError):
        service.get_file_history(
            repository,
            start_commit_hash=head(git, path),
            path="file0.txt",
            timeout=0.000001,
        )


# --- совместимость с Git 2.23 ---


def _git_223_executable() -> str:
    executable = os.environ.get(GIT_223_ENV)
    if not executable:
        pytest.skip(f"{GIT_223_ENV} is not set: portable Git 2.23 is unavailable")
    if not Path(executable).is_file():
        pytest.skip(f"{GIT_223_ENV} points to a missing executable: {executable}")
    return executable


def test_git_223_supports_file_history_arguments(
    make_repo: MakeRepo, git: Git
) -> None:
    executable = _git_223_executable()
    path = make_repo("fh-git223", commits=1)
    (path / "a.txt").write_text("content\n", encoding="utf-8")
    commit_all(git, path, "add a")
    git(path, "mv", "--", "a.txt", "b.txt")
    commit_all(git, path, "rename a to b")
    (path / "b.txt").write_text("changed\n", encoding="utf-8")
    final_hash = commit_all(git, path, "edit b")

    # Репозиторий читается обычным Git: на 2.23 проверяется именно запрос истории.
    repository, _, _ = load_repository(path)
    service = HistoryService(make_factory(git_executable=executable))
    diff_service = DiffService(make_factory(git_executable=executable))

    page = service.get_file_history(
        repository, start_commit_hash=final_hash, path="b.txt"
    )

    assert [entry.change_type for entry in page.entries] == [
        FileChangeType.MODIFIED,
        FileChangeType.RENAMED,
        FileChangeType.ADDED,
    ]
    assert page.entries[1].old_path == "a.txt"
    diff = diff_service.get_file_diff(
        repository, page.entries[1].commit, _file_change(page.entries[1])
    )
    assert "rename from a.txt" in diff.text
    assert "rename to b.txt" in diff.text
