"""IdentityService: валидация, запись Local/Global и частичный успех."""

from __future__ import annotations

from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    IdentityRefreshError,
    IdentityValueInvalidError,
    IdentityWriteError,
)
from git_visualizer.application.services.identity_service import (
    IdentityService,
    validate_identity_email,
    validate_identity_name,
)
from git_visualizer.domain.enums import IdentityField, IdentityScope
from git_visualizer.domain.models import (
    GitIdentity,
    GitIdentityValue,
    Repository,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError


def make_identity(
    *,
    local_name: str | None = None,
    local_email: str | None = None,
    global_name: str | None = None,
    global_email: str | None = None,
    effective_name: str | None = None,
    effective_email: str | None = None,
) -> GitIdentity:
    return GitIdentity(
        local=GitIdentityValue(name=local_name, email=local_email),
        global_scope=GitIdentityValue(
            name=global_name, email=global_email
        ),
        effective=GitIdentityValue(
            name=effective_name, email=effective_email
        ),
    )


class FakeGit:
    def __init__(
        self,
        *,
        identity: GitIdentity,
        fail_field: IdentityField | None = None,
        read_error: BaseException | None = None,
    ) -> None:
        self.identity = identity
        self.fail_field = fail_field
        self.read_error = read_error
        self.calls: list[tuple[IdentityScope, IdentityField, str]] = []
        self.read_calls = 0

    def get_identity(self) -> GitIdentity:
        self.read_calls += 1
        if self.read_error is not None:
            raise self.read_error
        return self.identity

    def set_identity_value(
        self, *, scope: IdentityScope, field: IdentityField, value: str
    ) -> None:
        self.calls.append((scope, field, value))
        if self.fail_field is field:
            raise GitCommandError(
                255,
                command=("git", "config", "--replace-all"),
                stderr=(
                    "error: could not lock config file .git/config: "
                    "Permission denied\n"
                ),
            )
        self.identity = _apply(self.identity, scope, field, value)


def _apply(
    identity: GitIdentity,
    scope: IdentityScope,
    field: IdentityField,
    value: str,
) -> GitIdentity:
    def updated(current: GitIdentityValue) -> GitIdentityValue:
        if field is IdentityField.NAME:
            return GitIdentityValue(name=value, email=current.email)
        return GitIdentityValue(name=current.name, email=value)

    if scope is IdentityScope.LOCAL:
        return make_identity(
            local_name=updated(identity.local).name,
            local_email=updated(identity.local).email,
            global_name=identity.global_scope.name,
            global_email=identity.global_scope.email,
            effective_name=identity.effective.name,
            effective_email=identity.effective.email,
        )
    return make_identity(
        local_name=identity.local.name,
        local_email=identity.local.email,
        global_name=updated(identity.global_scope).name,
        global_email=updated(identity.global_scope).email,
        effective_name=identity.effective.name,
        effective_email=identity.effective.email,
    )


def make_repository(tmp_path: Path) -> Repository:
    return Repository(
        path=tmp_path, name="repo", current_branch="main", head_commit="a" * 40
    )


def service_for(fake: FakeGit, requested: list[Path] | None = None) -> IdentityService:
    def factory(path: Path) -> FakeGit:
        if requested is not None:
            requested.append(path)
        return fake

    return IdentityService(factory)


# --- чтение ---


def test_read_returns_identity_from_port(tmp_path: Path) -> None:
    expected = make_identity(
        local_name="Local",
        local_email="local@example.com",
        global_name="Global",
        global_email="global@example.com",
        effective_name="Local",
        effective_email="local@example.com",
    )
    fake = FakeGit(identity=expected)
    requested: list[Path] = []

    result = service_for(fake, requested).read(make_repository(tmp_path))

    assert result == expected
    assert requested == [tmp_path]


# --- запись Local ---


def test_update_local_writes_name_then_email_and_rereads(tmp_path: Path) -> None:
    fake = FakeGit(identity=make_identity())
    service = service_for(fake)

    result = service.update_local(
        make_repository(tmp_path), name="Иван Петров", email="ivan@example.com"
    )

    assert fake.calls == [
        (IdentityScope.LOCAL, IdentityField.NAME, "Иван Петров"),
        (IdentityScope.LOCAL, IdentityField.EMAIL, "ivan@example.com"),
    ]
    assert result.scope is IdentityScope.LOCAL
    assert result.identity.local.name == "Иван Петров"
    assert result.identity.local.email == "ivan@example.com"
    # После записи значения перечитаны из Git.
    assert fake.read_calls == 1


def test_update_global_writes_only_global_scope(tmp_path: Path) -> None:
    fake = FakeGit(
        identity=make_identity(
            local_name="Local",
            local_email="local@example.com",
            effective_name="Local",
            effective_email="local@example.com",
        )
    )

    result = service_for(fake).update_global(
        make_repository(tmp_path),
        name="Global",
        email="global@example.com",
    )

    assert [call[0] for call in fake.calls] == [
        IdentityScope.GLOBAL,
        IdentityScope.GLOBAL,
    ]
    assert result.scope is IdentityScope.GLOBAL
    assert result.identity.local.name == "Local"
    assert result.identity.global_scope.name == "Global"


# --- валидация ---


@pytest.mark.parametrize(
    ("name", "email"),
    [
        ("", "user@example.com"),
        ("   ", "user@example.com"),
        ("\t", "user@example.com"),
        ("Ivan\nPetrov", "user@example.com"),
        ("Ivan\rPetrov", "user@example.com"),
        ("Ivan", ""),
        ("Ivan", "   "),
        ("Ivan", "user@example.com\n"),
        ("Ivan", "user@example.com\r"),
        ("Ivan\x00Petrov", "user@example.com"),
    ],
)
def test_invalid_values_are_rejected_before_git(
    tmp_path: Path, name: str, email: str
) -> None:
    fake = FakeGit(identity=make_identity())

    with pytest.raises(IdentityValueInvalidError):
        service_for(fake).update_local(
            make_repository(tmp_path), name=name, email=email
        )

    assert fake.calls == []


def test_email_format_is_not_validated_strictly() -> None:
    # Git допускает необычные идентификаторы; строгая RFC-проверка запрещена ТЗ.
    assert validate_identity_email("  not-an-email  ") == "not-an-email"
    assert validate_identity_name("  Иван Петров  ") == "Иван Петров"


# --- частичный отказ ---


def test_partial_write_keeps_first_field_and_rereads_values(
    tmp_path: Path,
) -> None:
    fake = FakeGit(
        identity=make_identity(
            local_email="old@example.com",
            effective_email="old@example.com",
        ),
        fail_field=IdentityField.EMAIL,
    )

    with pytest.raises(IdentityWriteError) as info:
        service_for(fake).update_local(
            make_repository(tmp_path),
            name="New Name",
            email="new@example.com",
        )

    error = info.value
    assert error.scope is IdentityScope.LOCAL
    assert error.saved_fields == (IdentityField.NAME,)
    assert error.failed_field is IdentityField.EMAIL
    assert error.identity is not None
    assert error.identity.local.name == "New Name"
    assert error.identity.local.email == "old@example.com"
    assert "Saved fields: name" in error.technical_details()
    # Автоматического rollback нет: только две записи, без обратной.
    assert fake.calls == [
        (IdentityScope.LOCAL, IdentityField.NAME, "New Name"),
        (IdentityScope.LOCAL, IdentityField.EMAIL, "new@example.com"),
    ]


def test_failure_on_first_field_saves_nothing(tmp_path: Path) -> None:
    fake = FakeGit(identity=make_identity(), fail_field=IdentityField.NAME)

    with pytest.raises(IdentityWriteError) as info:
        service_for(fake).update_global(
            make_repository(tmp_path),
            name="New Name",
            email="new@example.com",
        )

    assert info.value.saved_fields == ()
    assert info.value.failed_field is IdentityField.NAME
    assert fake.calls == [
        (IdentityScope.GLOBAL, IdentityField.NAME, "New Name")
    ]


def test_refresh_failure_after_success_is_reported(tmp_path: Path) -> None:
    fake = FakeGit(
        identity=make_identity(),
        read_error=GitCommandError(128, stderr="fatal: bad config\n"),
    )

    with pytest.raises(IdentityRefreshError) as info:
        service_for(fake).update_local(
            make_repository(tmp_path), name="New", email="new@example.com"
        )

    assert info.value.scope is IdentityScope.LOCAL
    assert info.value.saved_fields == (
        IdentityField.NAME,
        IdentityField.EMAIL,
    )
    assert "Saved fields: name, email" in info.value.technical_details()


def test_refresh_failure_during_partial_write_is_kept(
    tmp_path: Path,
) -> None:
    fake = FakeGit(
        identity=make_identity(),
        fail_field=IdentityField.EMAIL,
        read_error=GitCommandError(128, stderr="fatal: bad config\n"),
    )

    with pytest.raises(IdentityWriteError) as info:
        service_for(fake).update_local(
            make_repository(tmp_path), name="New", email="new@example.com"
        )

    assert info.value.identity is None
    assert info.value.refresh_error is not None
    assert "Failed to re-read identity" in info.value.technical_details()
