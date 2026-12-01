"""Аргументы и вызовы Git-команд тегов: без реального репозитория."""

from pathlib import Path

import pytest

from git_visualizer.infrastructure.git.git_errors import GitCommandError
from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_create_annotated_tag_arguments,
    build_create_lightweight_tag_arguments,
    build_delete_remote_tag_arguments,
    build_delete_tag_arguments,
    build_fetch_arguments,
    build_push_tag_arguments,
    build_validate_tag_name_arguments,
)
from git_visualizer.infrastructure.git.git_runner import GitResult

HASH = "a" * 40
TAGS_OUTPUT = (
    f"refs/tags/light\0{HASH}\0\0commit\0\0light subject\n"
    f"refs/tags/ann\0{'b' * 40}\0{HASH}\0tag\0commit\0ann subject\n"
)


class FakeRunner:
    def __init__(self, *, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def run(self, args: list[str], **kwargs: object) -> GitResult:
        self.calls.append((list(args), dict(kwargs)))
        if self.returncode != 0:
            raise GitCommandError(
                self.returncode,
                command=("git", *args),
                stdout=self.stdout,
                stderr=self.stderr,
            )
        return GitResult(
            command=("git", *args),
            returncode=self.returncode,
            stdout=self.stdout,
            stderr=self.stderr,
        )


def repository(runner: FakeRunner) -> GitRepository:
    return GitRepository(runner, Path("repo"))  # type: ignore[arg-type]


# --- argv ---


def test_validate_tag_name_uses_full_tag_ref() -> None:
    assert build_validate_tag_name_arguments(" v1 ") == [
        "check-ref-format",
        "refs/tags/v1",
    ]


def test_lightweight_tag_arguments() -> None:
    arguments = build_create_lightweight_tag_arguments("v1.0", HASH)

    assert arguments == ["tag", "v1.0", HASH]
    assert "--annotate" not in arguments
    assert "-F" not in arguments


def test_annotated_tag_arguments_read_message_from_stdin() -> None:
    arguments = build_create_annotated_tag_arguments("release", HASH)

    assert arguments == [
        "tag",
        "--annotate",
        "--cleanup=verbatim",
        "-F",
        "-",
        "release",
        HASH,
    ]
    assert "message" not in arguments
    assert "--message" not in arguments


def test_delete_tag_arguments() -> None:
    assert build_delete_tag_arguments("v1") == ["tag", "--delete", "v1"]


def test_push_one_tag_uses_full_ref_and_never_tags_or_force() -> None:
    arguments = build_push_tag_arguments("origin", "v1")

    assert arguments == ["push", "origin", "refs/tags/v1"]
    assert "--tags" not in arguments
    assert "--force" not in arguments


def test_delete_remote_tag_uses_empty_source_refspec() -> None:
    arguments = build_delete_remote_tag_arguments("origin", "v1")

    assert arguments == ["push", "origin", ":refs/tags/v1"]
    assert "--delete" not in arguments
    assert "--force" not in arguments


def test_fetch_tags_is_explicit_option_of_existing_fetch() -> None:
    assert build_fetch_arguments("origin") == ["fetch", "origin"]
    assert build_fetch_arguments("origin", tags=True) == [
        "fetch",
        "origin",
        "--tags",
    ]


@pytest.mark.parametrize(
    ("builder", "args"),
    [
        (build_validate_tag_name_arguments, ("  ",)),
        (build_create_lightweight_tag_arguments, ("", HASH)),
        (build_create_lightweight_tag_arguments, ("v1", "  ")),
        (build_create_annotated_tag_arguments, ("", HASH)),
        (build_create_annotated_tag_arguments, ("v1", "")),
        (build_delete_tag_arguments, ("",)),
        (build_push_tag_arguments, ("", "v1")),
        (build_push_tag_arguments, ("origin", " ")),
        (build_delete_remote_tag_arguments, ("", "v1")),
        (build_delete_remote_tag_arguments, ("origin", "")),
        (build_fetch_arguments, ("",)),
    ],
)
def test_builders_reject_empty_values(builder, args) -> None:
    with pytest.raises(ValueError):
        builder(*args)


def test_shell_metacharacters_stay_inside_single_arguments() -> None:
    arguments = build_create_lightweight_tag_arguments("v1; rm -rf /", HASH)

    assert arguments == ["tag", "v1; rm -rf /", HASH]


# --- вызовы GitRepository ---


def test_get_tags_uses_no_optional_locks_and_parses_output() -> None:
    runner = FakeRunner(stdout=TAGS_OUTPUT)

    tags = repository(runner).get_tags()

    assert [tag.name for tag in tags] == ["light", "ann"]
    assert tags[0].target_commit_hash == HASH
    assert tags[1].is_annotated is True
    assert tags[1].target_commit_hash == HASH
    args = runner.calls[0][0]
    assert args[:2] == ["--no-optional-locks", "for-each-ref"]
    assert args[-1] == "refs/tags"
    assert "%(*objectname)" in args[2]


def test_validate_tag_name_failure_is_propagated_with_code_and_empty_stderr() -> None:
    runner = FakeRunner(returncode=1)

    with pytest.raises(GitCommandError) as info:
        repository(runner).validate_tag_name("bad..name")

    assert info.value.returncode == 1
    assert info.value.stderr == ""
    assert runner.calls[0][0] == ["check-ref-format", "refs/tags/bad..name"]


def test_annotated_tag_message_is_passed_via_stdin_verbatim() -> None:
    runner = FakeRunner()
    message = "Subject line\n\n  indented body\n\ttabbed\n\nlast\n"

    repository(runner).create_annotated_tag("release", HASH, message)

    args, kwargs = runner.calls[0]
    assert args == [
        "tag",
        "--annotate",
        "--cleanup=verbatim",
        "-F",
        "-",
        "release",
        HASH,
    ]
    assert kwargs["stdin_data"] == message
    assert message not in args


def test_lightweight_tag_and_delete_tag_do_not_use_stdin() -> None:
    runner = FakeRunner()

    repository(runner).create_lightweight_tag("v1", HASH)
    repository(runner).delete_tag("v1")

    assert runner.calls[0][0] == ["tag", "v1", HASH]
    assert runner.calls[1][0] == ["tag", "--delete", "v1"]
    assert all("stdin_data" not in kwargs for _, kwargs in runner.calls)


def test_push_tag_and_delete_remote_tag_pass_network_timeout() -> None:
    runner = FakeRunner()

    repository(runner).push_tag("origin", "v1", timeout=120.0)
    repository(runner).delete_remote_tag("origin", "v1", timeout=120.0)

    assert runner.calls[0][0] == ["push", "origin", "refs/tags/v1"]
    assert runner.calls[1][0] == ["push", "origin", ":refs/tags/v1"]
    assert [kwargs["timeout"] for _, kwargs in runner.calls] == [120.0, 120.0]


def test_fetch_with_tags_passes_flag_and_timeout() -> None:
    runner = FakeRunner(stdout="")

    repository(runner).fetch("origin", timeout=120.0, tags=True)

    args, kwargs = runner.calls[0]
    assert args == ["fetch", "origin", "--tags"]
    assert kwargs["timeout"] == 120.0
