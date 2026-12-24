"""``GitRepository.get_file_history`` без запуска Git: argv, дедупликация и fallback.

Разбор самого вывода проверяется в ``test_history_parser.py``; здесь — поведение
Infrastructure: кумулятивный ``--max-count`` без ``--skip``, передача таймаута и
дополнительный вызов ``diff-tree`` для записи без блока статуса (ТЗ §39.5 п. 6).
"""

from __future__ import annotations

from pathlib import Path

import pytest

import git_visualizer.infrastructure.git.git_repository as repository_module
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_commit_files_arguments,
)
from git_visualizer.infrastructure.git.git_runner import GitBytesResult, GitResult

SEP = "\x1fabc123\x1f"
H1, H2, H3 = "1" * 40, "2" * 40, "3" * 40


class FakeRunner:
    """Подменяет ``GitRunner``: отдаёт заранее заданные ответы по очереди."""

    def __init__(self, *outputs: str, raw_outputs=()) -> None:
        self.outputs = list(outputs)
        self.raw_outputs = list(raw_outputs)
        self.calls: list[tuple[list[str], float | None]] = []
        self.raw_calls: list[tuple[list[str], float | None, int, bool]] = []

    def run(self, args, *, cwd, check=True, timeout=None, stdin_data=None) -> GitResult:
        self.calls.append((list(args), timeout))
        stdout = self.outputs.pop(0) if self.outputs else ""
        return GitResult(
            command=("git", *args),
            returncode=0,
            stdout=stdout,
            stderr="",
        )

    def run_bytes(self, args, *, cwd, timeout=None, max_bytes, check=True) -> GitBytesResult:
        self.calls.append((list(args), timeout))
        self.raw_calls.append((list(args), timeout, max_bytes, check))
        assert self.raw_outputs, "unexpected local object read"
        code, stdout, stderr = self.raw_outputs.pop(0)
        assert len(stdout) <= max_bytes
        assert code == 0 or not check
        return GitBytesResult(command=("git", *args), returncode=code,
                              stdout=stdout, stderr=stderr)


def record(**overrides: str) -> str:
    fields = {
        "hash": H1,
        "short": H1[:7],
        "parents": "",
        "an": "Ann",
        "ae": "ann@example.com",
        "ad": "2024-01-02T03:04:05+01:00",
        "cn": "Carl",
        "ce": "carl@example.com",
        "cd": "2024-01-03T10:00:00-05:30",
        "refs": "",
        "subject": "Subject",
        "body": "",
    }
    fields.update(overrides)
    return SEP.join(fields.values())


def log_output(*entries: str) -> str:
    return "".join(entries)


def entry(record_token: str, status: str | None = None, paths=()) -> str:
    tokens = [record_token]
    if status is not None:
        tokens.append("\n" + status)
        tokens.extend(paths)
    return "\0".join(tokens) + "\0"


def make_repository(monkeypatch: pytest.MonkeyPatch, runner: FakeRunner, tmp_path: Path) -> GitRepository:
    monkeypatch.setattr(
        repository_module, "new_history_separator", lambda: SEP
    )
    return GitRepository(runner, tmp_path)


def test_get_file_history_uses_cumulative_max_count_without_skip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = FakeRunner(log_output())
    repository = make_repository(monkeypatch, runner, tmp_path)

    repository.get_file_history(
        start_commit_hash=H1,
        path="file.txt",
        limit=100,
        skip=100,
        timeout=12.5,
    )

    args, timeout = runner.calls[0]
    assert f"--max-count={201}" in args  # skip + limit + 1, в коммитах
    assert not any(arg.startswith("--skip") for arg in args)
    assert timeout == 12.5
    assert args[-3:] == [H1, "--", "file.txt"]
    assert args[0] == "--literal-pathspecs"


def test_get_file_history_parses_entries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = log_output(
        entry(record(hash=H1, parents=H2), "M", ("file.txt",)),
        entry(record(hash=H2), "A", ("file.txt",)),
    )
    repository = make_repository(monkeypatch, FakeRunner(output), tmp_path)

    entries = repository.get_file_history(
        start_commit_hash=H1, path="file.txt", limit=10, skip=0, timeout=5.0
    )

    assert [item.change_type for item in entries] == [
        FileChangeType.MODIFIED,
        FileChangeType.ADDED,
    ]
    assert [item.commit.hash for item in entries] == [H1, H2]


def test_fallback_uses_diff_tree_without_a_pathspec_and_matches_the_old_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Запись без блока статуса; diff-tree сообщает переименование старого пути.
    output = log_output(entry(record(hash=H1, parents=H2), None))
    files_output = "R100\0old.txt\0file.txt\0"
    runner = FakeRunner(output, files_output)
    repository = make_repository(monkeypatch, runner, tmp_path)

    entries = repository.get_file_history(
        start_commit_hash=H1, path="old.txt", limit=10, skip=0, timeout=5.0
    )

    assert len(entries) == 1
    assert entries[0].change_type is FileChangeType.RENAMED
    assert entries[0].path == "file.txt"
    assert entries[0].old_path == "old.txt"
    # Fallback — существующий builder списка файлов, без pathspec.
    assert runner.calls[1][0] == build_commit_files_arguments(
        commit_hash=H1, parent_hash=H2
    )


def test_fallback_keeps_entries_with_a_status_without_extra_git_calls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = log_output(entry(record(hash=H1, parents=H2), "M", ("file.txt",)))
    runner = FakeRunner(output)
    repository = make_repository(monkeypatch, runner, tmp_path)

    entries = repository.get_file_history(
        start_commit_hash=H1, path="file.txt", limit=10, skip=0, timeout=5.0
    )

    assert len(entries) == 1
    assert entries[0].change_type is FileChangeType.MODIFIED
    assert len(runner.calls) == 1, "fallback не нужен, если статус уже известен"


def test_fallback_leaves_change_type_none_without_a_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = log_output(entry(record(hash=H1, parents=H2), None))
    files_output = "M\0other.txt\0"
    repository = make_repository(monkeypatch, FakeRunner(output, files_output), tmp_path)

    entries = repository.get_file_history(
        start_commit_hash=H1, path="file.txt", limit=10, skip=0, timeout=5.0
    )

    assert entries[0].change_type is None
    assert entries[0].path == "file.txt"
    assert entries[0].old_path is None


def test_fallback_for_a_root_commit_uses_the_empty_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = log_output(entry(record(hash=H1, parents=""), None))
    (tmp_path / ".git" / "objects").mkdir(parents=True)
    # A missing log parent is not proof of a root (shallow history). The
    # fallback must inspect the physical commit through the local-read guard.
    physical_root = (f"tree {H2}\nauthor Ann <ann@example.com> 1700000000 +0000\n"
                     "committer Carl <carl@example.com> 1700000000 +0000\n\nroot\n").encode()
    runner = FakeRunner(output, raw_outputs=(
        (0, b"git version 2.56.1.windows.1\n", ""),
        (1, b"", ""),  # no partial-clone config
        (0, b".git/objects\n", ""),
        (0, physical_root, ""),
        (0, b"A\0file.txt\0", ""),
    ))
    repository = make_repository(monkeypatch, runner, tmp_path)

    entries = repository.get_file_history(
        start_commit_hash=H1, path="file.txt", limit=10, skip=0, timeout=5.0
    )

    assert entries[0].change_type is FileChangeType.ADDED
    assert entries[0].path == "file.txt"
    assert not runner.raw_outputs and len(runner.calls) == 6
    args = [call[0] for call in runner.raw_calls]
    assert args[0] == ["--no-lazy-fetch", "--version"]
    assert args[1][:4] == ["config", "--null", "--name-only", "--get-regexp"]
    assert args[2] == ["rev-parse", "--git-path", "objects"]
    assert args[3] == ["--no-lazy-fetch", "cat-file", "-p", H1]
    assert args[4] == ["--no-lazy-fetch", *build_commit_files_arguments(
        commit_hash=H1, parent_hash=None
    )]


def test_get_file_history_validates_arguments_before_running_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = FakeRunner()
    repository = make_repository(monkeypatch, runner, tmp_path)

    for kwargs in (
        {"start_commit_hash": H1, "path": "file.txt", "limit": 0, "skip": 0},
        {"start_commit_hash": H1, "path": "file.txt", "limit": 10, "skip": -1},
        {"start_commit_hash": "", "path": "file.txt", "limit": 10, "skip": 0},
        {"start_commit_hash": H1, "path": "", "limit": 10, "skip": 0},
    ):
        with pytest.raises(ValueError):
            repository.get_file_history(timeout=5.0, **kwargs)

    assert runner.calls == []
