"""TagService: проверки до запуска Git и передача сообщения (FR-TAG-01–04)."""

from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    InvalidTagMessageError,
    InvalidTagNameError,
    TagAlreadyExistsError,
    TagNotFoundError,
)
from git_visualizer.application.services.tag_service import (
    TagService,
    normalize_tag_name,
    validate_tag_name,
)
from git_visualizer.domain.models import Repository, Tag
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError,
    GitNotFoundError,
)

H1 = "1" * 40
H2 = "2" * 40


class FakeGit:
    def __init__(
        self,
        *,
        tags: tuple[Tag, ...] = (),
        validate_error: BaseException | None = None,
    ) -> None:
        self.tags = tags
        self.validate_error = validate_error
        self.validated: list[str] = []
        self.lightweight_created: list[tuple[str, str]] = []
        self.annotated_created: list[tuple[str, str, str]] = []
        self.deleted: list[str] = []

    def get_tags(self) -> tuple[Tag, ...]:
        return self.tags

    def validate_tag_name(self, name: str) -> None:
        self.validated.append(name)
        if self.validate_error is not None:
            raise self.validate_error

    def create_lightweight_tag(self, name: str, commit_hash: str) -> None:
        self.lightweight_created.append((name, commit_hash))

    def create_annotated_tag(
        self, name: str, commit_hash: str, message: str
    ) -> None:
        self.annotated_created.append((name, commit_hash, message))

    def delete_tag(self, name: str) -> None:
        self.deleted.append(name)


def make_repository(tmp_path: Path) -> Repository:
    return Repository(
        path=tmp_path, name="repo", current_branch="main", head_commit=H1
    )


def service_for(git: FakeGit) -> TagService:
    return TagService(lambda path: git)  # type: ignore[arg-type]


def tag(name: str, *, object_hash: str = H1, target: str | None = H1) -> Tag:
    return Tag(
        name=name,
        object_hash=object_hash,
        target_commit_hash=target,
        is_annotated=False,
    )


# --- имя ---


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [(" v1 ", "v1"), ("\tv1.0\n", "v1.0"), ("release/2026", "release/2026")],
)
def test_normalize_tag_name_removes_surrounding_whitespace(
    raw: str, normalized: str
) -> None:
    assert normalize_tag_name(raw) == normalized


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "-d", "bad\x00name", "bad\nname"],
)
def test_normalize_rejects_obviously_invalid_names(bad: str) -> None:
    with pytest.raises(InvalidTagNameError):
        normalize_tag_name(bad)


def test_check_ref_format_failure_becomes_application_error(tmp_path: Path) -> None:
    # Решение 59: check-ref-format при недопустимом имени даёт код 1 с пустым stderr.
    git = FakeGit(validate_error=GitCommandError(1, stderr=""))

    with pytest.raises(InvalidTagNameError):
        validate_tag_name(git, "bad..name")  # type: ignore[arg-type]

    assert git.validated == ["bad..name"]


def test_other_git_errors_are_not_mistaken_for_invalid_name() -> None:
    git = FakeGit(validate_error=GitNotFoundError("git"))

    with pytest.raises(GitNotFoundError):
        validate_tag_name(git, "v1")  # type: ignore[arg-type]


def test_git_failure_with_stderr_is_propagated() -> None:
    error = GitCommandError(128, stderr="fatal: not a git repository")
    git = FakeGit(validate_error=error)

    with pytest.raises(GitCommandError) as info:
        validate_tag_name(git, "v1")  # type: ignore[arg-type]

    assert info.value is error


# --- создание lightweight ---


def test_lightweight_tag_is_created_on_selected_commit(tmp_path: Path) -> None:
    git = FakeGit()

    service_for(git).create_lightweight_tag(make_repository(tmp_path), " v1 ", H2)

    assert git.validated == ["v1"]
    assert git.lightweight_created == [("v1", H2)]


def test_existing_tag_is_not_overwritten(tmp_path: Path) -> None:
    git = FakeGit(tags=(tag("v1"),))

    with pytest.raises(TagAlreadyExistsError):
        service_for(git).create_lightweight_tag(
            make_repository(tmp_path), "v1", H2
        )

    assert git.lightweight_created == []


def test_empty_target_commit_is_rejected(tmp_path: Path) -> None:
    git = FakeGit()

    with pytest.raises(ValueError):
        service_for(git).create_lightweight_tag(
            make_repository(tmp_path), "v1", "  "
        )

    assert git.lightweight_created == []


# --- создание annotated ---


def test_annotated_tag_requires_non_empty_message(tmp_path: Path) -> None:
    git = FakeGit()

    with pytest.raises(InvalidTagMessageError):
        service_for(git).create_annotated_tag(
            make_repository(tmp_path), "v1", H1, " \n\t "
        )

    assert git.annotated_created == []


def test_multiline_message_is_passed_verbatim(tmp_path: Path) -> None:
    git = FakeGit()
    message = "Subject\n\n  indented line\n\ttabbed\nlast line\n"

    service_for(git).create_annotated_tag(
        make_repository(tmp_path), "v1", H1, message
    )

    assert git.annotated_created == [("v1", H1, message)]
    assert git.annotated_created[0][2] == message


def test_annotated_tag_also_rejects_existing_name(tmp_path: Path) -> None:
    git = FakeGit(tags=(tag("v1"),))

    with pytest.raises(TagAlreadyExistsError):
        service_for(git).create_annotated_tag(
            make_repository(tmp_path), "v1", H1, "msg"
        )

    assert git.annotated_created == []


# --- удаление ---


def test_delete_tag_removes_only_selected_local_tag(tmp_path: Path) -> None:
    git = FakeGit(tags=(tag("v1"), tag("v2")))

    service_for(git).delete_tag(make_repository(tmp_path), " v1 ")

    assert git.deleted == ["v1"]


def test_delete_missing_tag_is_rejected_before_git(tmp_path: Path) -> None:
    git = FakeGit(tags=(tag("v2"),))

    with pytest.raises(TagNotFoundError):
        service_for(git).delete_tag(make_repository(tmp_path), "v1")

    assert git.deleted == []
