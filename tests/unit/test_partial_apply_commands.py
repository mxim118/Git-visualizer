"""Unit-тесты argv и stdin для ``git apply --cached`` (FR-CHANGES-09–10)."""

from pathlib import Path

import pytest

from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_apply_patch_arguments,
)
from git_visualizer.infrastructure.git.git_runner import GitResult


def test_stage_check_arguments_read_patch_from_stdin() -> None:
    assert build_apply_patch_arguments(check=True) == [
        "apply",
        "--cached",
        "--check",
        "--recount",
        "-",
    ]


def test_stage_apply_arguments_read_patch_from_stdin() -> None:
    assert build_apply_patch_arguments() == [
        "apply",
        "--cached",
        "--recount",
        "-",
    ]


def test_unstage_arguments_use_reverse_before_check() -> None:
    assert build_apply_patch_arguments(reverse=True, check=True) == [
        "apply",
        "--cached",
        "--reverse",
        "--check",
        "--recount",
        "-",
    ]
    assert build_apply_patch_arguments(reverse=True) == [
        "apply",
        "--cached",
        "--reverse",
        "--recount",
        "-",
    ]


@pytest.mark.parametrize("check", (True, False))
@pytest.mark.parametrize("reverse", (True, False))
def test_forbidden_apply_flags_are_never_used(check: bool, reverse: bool) -> None:
    arguments = build_apply_patch_arguments(check=check, reverse=reverse)

    for forbidden in ("--unidiff-zero", "--reject", "--3way", "--unsafe-paths"):
        assert forbidden not in arguments
    assert "-" == arguments[-1]
    assert arguments[1] == "--cached"


class RecordingRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def run(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        return GitResult(command=("git", *args), returncode=0, stdout="", stderr="")


def test_patch_is_passed_through_stdin() -> None:
    runner = RecordingRunner()
    repository = GitRepository(runner, Path("repo"))  # type: ignore[arg-type]
    patch = "diff --git a/file.txt b/file.txt\n"

    repository.apply_patch_to_index(patch, reverse=False, check=True)

    args, kwargs = runner.calls[0]
    assert args == ["apply", "--cached", "--check", "--recount", "-"]
    assert kwargs["stdin_data"] == patch
    assert kwargs["cwd"] == Path("repo")


def test_empty_patch_is_rejected_before_git() -> None:
    runner = RecordingRunner()
    repository = GitRepository(runner, Path("repo"))  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        repository.apply_patch_to_index("", reverse=False, check=False)

    assert runner.calls == []
