"""Unit-тесты аргументов и чтения Git Identity через порт."""

from pathlib import Path

import pytest

from git_visualizer.domain.enums import IdentityField, IdentityScope
from git_visualizer.domain.models import GitIdentityValue
from git_visualizer.infrastructure.git.git_errors import GitCommandError
from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_identity_read_arguments,
    build_identity_write_arguments,
)
from git_visualizer.infrastructure.git.git_runner import GitResult


class FakeRunner:
    def __init__(self, results: list[tuple[int, str]]) -> None:
        self.results = list(results)
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def run(self, args: list[str], **kwargs: object) -> GitResult:
        self.calls.append((list(args), dict(kwargs)))
        if not self.results:
            raise AssertionError("unexpected Git call")
        returncode, stdout = self.results.pop(0)
        return GitResult(
            command=("git", *args),
            returncode=returncode,
            stdout=stdout,
            stderr=(
                ""
                if returncode == 0
                else "fatal: unable to read config file\n"
            ),
        )


def test_read_arguments_use_local_global_and_effective_commands() -> None:
    assert build_identity_read_arguments(
        scope=IdentityScope.LOCAL, field=IdentityField.NAME
    ) == ["config", "--local", "--get", "user.name"]
    assert build_identity_read_arguments(
        scope=IdentityScope.LOCAL, field=IdentityField.EMAIL
    ) == ["config", "--local", "--get", "user.email"]
    assert build_identity_read_arguments(
        scope=IdentityScope.GLOBAL, field=IdentityField.NAME
    ) == ["config", "--global", "--get", "user.name"]
    assert build_identity_read_arguments(
        scope=IdentityScope.GLOBAL, field=IdentityField.EMAIL
    ) == ["config", "--global", "--get", "user.email"]
    assert build_identity_read_arguments(
        scope=None, field=IdentityField.NAME
    ) == ["config", "--get", "user.name"]
    assert build_identity_read_arguments(
        scope=None, field=IdentityField.EMAIL
    ) == ["config", "--get", "user.email"]


def test_write_arguments_use_replace_all_and_one_value_argv() -> None:
    assert build_identity_write_arguments(
        scope=IdentityScope.LOCAL, field=IdentityField.NAME, value="Имя Фамилия"
    ) == ["config", "--local", "--replace-all", "user.name", "Имя Фамилия"]
    assert build_identity_write_arguments(
        scope=IdentityScope.GLOBAL,
        field=IdentityField.EMAIL,
        value="user@example.com",
    ) == [
        "config",
        "--global",
        "--replace-all",
        "user.email",
        "user@example.com",
    ]
    # Значение с пробелами и Unicode — ровно один argv, без shell-разбиения.
    arguments = build_identity_write_arguments(
        scope=IdentityScope.LOCAL,
        field=IdentityField.NAME,
        value="Иван Петров",
    )
    assert arguments[-1] == "Иван Петров"
    assert len(arguments) == 5


def test_get_identity_reads_all_scopes_and_missing_key_is_none() -> None:
    runner = FakeRunner(
        [
            (0, "Local Name\n"),
            (0, "local@example.com\n"),
            (1, ""),
            (1, ""),
            (0, "Local Name\n"),
            (1, ""),
        ]
    )
    repository = GitRepository(runner, Path("repo"))  # type: ignore[arg-type]

    identity = repository.get_identity()

    assert identity.local == GitIdentityValue(
        name="Local Name", email="local@example.com"
    )
    assert identity.global_scope == GitIdentityValue()
    assert identity.effective == GitIdentityValue(name="Local Name")
    assert [call[0] for call in runner.calls] == [
        ["config", "--local", "--get", "user.name"],
        ["config", "--local", "--get", "user.email"],
        ["config", "--global", "--get", "user.name"],
        ["config", "--global", "--get", "user.email"],
        ["config", "--get", "user.name"],
        ["config", "--get", "user.email"],
    ]
    # Каждое чтение допускает отсутствующий ключ: код 1 обрабатывается как None.
    assert all(call[1]["check"] is False for call in runner.calls)


def test_get_identity_trims_only_git_line_ending() -> None:
    runner = FakeRunner(
        [
            (0, " Name with spaces \n"),
            (0, "mail@example.com\r\n"),
            (1, ""),
            (1, ""),
            (0, " Name with spaces \n"),
            (0, "mail@example.com\r\n"),
        ]
    )
    repository = GitRepository(runner, Path("repo"))  # type: ignore[arg-type]

    identity = repository.get_identity()

    assert identity.local.name == " Name with spaces "
    assert identity.local.email == "mail@example.com"


def test_get_identity_raises_on_real_error() -> None:
    runner = FakeRunner([(128, "")])
    repository = GitRepository(runner, Path("repo"))  # type: ignore[arg-type]

    with pytest.raises(GitCommandError) as info:
        repository.get_identity()

    assert info.value.returncode == 128
    assert info.value.command[:4] == (
        "git",
        "config",
        "--local",
        "--get",
    )


def test_set_identity_value_writes_exact_command() -> None:
    runner = FakeRunner([(0, ""), (0, "")])
    repository = GitRepository(runner, Path("repo"))  # type: ignore[arg-type]

    repository.set_identity_value(
        scope=IdentityScope.GLOBAL,
        field=IdentityField.EMAIL,
        value="user@example.com",
    )
    repository.set_identity_value(
        scope=IdentityScope.LOCAL,
        field=IdentityField.NAME,
        value="Имя",
    )

    assert runner.calls == [
        (
            ["config", "--global", "--replace-all", "user.email", "user@example.com"],
            {"cwd": Path("repo"), "check": True},
        ),
        (
            ["config", "--local", "--replace-all", "user.name", "Имя"],
            {"cwd": Path("repo"), "check": True},
        ),
    ]
