"""Аргументы Init Repository и запуск из существующего каталога (FR-REPO-08)."""

from pathlib import Path

from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_init_arguments,
)
from git_visualizer.infrastructure.git.git_runner import GitResult


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def run(self, args: list[str], **kwargs: object) -> GitResult:
        self.calls.append((list(args), dict(kwargs)))
        return GitResult(command=("git", *args), returncode=0, stdout="", stderr="")


def test_init_arguments_are_non_bare_without_initial_branch_and_initial_commit() -> None:
    target = Path("C:/projects/Пример проекта с пробелами")

    arguments = build_init_arguments(target)

    assert arguments == ["init", "--quiet", str(target)]
    assert "--bare" not in arguments
    assert not any(argument.startswith("--initial-branch") for argument in arguments)
    # Целевой путь — ровно один argv, без shell-разбиения по пробелам.
    assert arguments[-1] == str(target)


def test_init_runs_from_existing_probe_with_absolute_target(tmp_path: Path) -> None:
    probe = tmp_path / "existing"
    probe.mkdir()
    target = probe / "новый проект"
    runner = FakeRunner()
    repository = GitRepository(runner, probe)  # type: ignore[arg-type]

    repository.init_repository(target)

    assert runner.calls == [
        (["init", "--quiet", str(target)], {"cwd": probe, "check": True})
    ]
