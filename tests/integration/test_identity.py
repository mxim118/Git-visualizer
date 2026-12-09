"""Integration-тесты Git Identity на реальном Git и в GUI.

Global-конфигурация изолирована временным HOME/USERPROFILE: реальные настройки
пользователя не читаются и не изменяются. Существующая общая фикстура
``tests/integration/conftest.py`` выставляет ``GIT_CONFIG_GLOBAL=os.devnull``;
локальная фикстура ниже снимает её и направляет Git в временный HOME.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox

from git_visualizer.application.errors import (
    IdentityValueInvalidError,
    IdentityWriteError,
)
from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.application.services.changes_service import ChangesService
from git_visualizer.application.services.commit_service import CommitService
from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.application.services.git_environment_service import (
    GitEnvironmentService,
)
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.application.services.identity_service import IdentityService
from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.application.services.remote_service import RemoteService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.application.services.tag_service import TagService
from git_visualizer.domain.enums import IdentityField, IdentityScope
from git_visualizer.domain.models import GitIdentityValue
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError,
    GitErrorKind,
)
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.windows.main_window import MainWindow

Git = Callable[..., str]
MakeRepo = Callable[..., Path]


@pytest.fixture
def isolated_global_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """Временный HOME для global-конфига Git (без реальных настроек)."""
    home = tmp_path / "identity-home"
    home.mkdir()
    for variable in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(variable, str(home))
    # conftest отключает global config через GIT_CONFIG_GLOBAL=os.devnull;
    # для этих тестов нужен настоящий файл внутри временного HOME.
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    return home


def make_factory():
    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return factory


def open_repository(path: Path):
    return RepositoryService(make_factory()).open_repository(path)


def identity_service() -> IdentityService:
    return IdentityService(make_factory())


def read_identity(repo: Path):
    return make_factory()(repo).get_identity()


# --- чтение и области ---


def test_read_reports_missing_and_scope_values(
    isolated_global_home: Path, tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    repo = make_repo("identity-read", commits=1)
    repository = open_repository(repo)
    service = identity_service()

    empty = service.read(repository)
    assert empty.local == GitIdentityValue()
    assert empty.global_scope == GitIdentityValue()
    assert empty.effective == GitIdentityValue()

    git(repo, "config", "--global", "user.name", "Global User")
    git(repo, "config", "--global", "user.email", "global@example.com")

    global_only = service.read(repository)
    assert global_only.local == GitIdentityValue()
    assert global_only.global_scope == GitIdentityValue(
        name="Global User", email="global@example.com"
    )
    assert global_only.effective == global_only.global_scope

    result = service.update_local(
        repository, name="Local User", email="local@example.com"
    )
    assert result.identity.local == GitIdentityValue(
        name="Local User", email="local@example.com"
    )
    assert result.identity.global_scope == GitIdentityValue(
        name="Global User", email="global@example.com"
    )
    # Local перекрывает Global и становится Effective.
    assert result.identity.effective == result.identity.local


def test_local_update_writes_only_repository_config(
    isolated_global_home: Path, tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    repo = make_repo("identity-local", commits=1)
    git(repo, "config", "--global", "user.name", "Global User")
    git(repo, "config", "--global", "user.email", "global@example.com")
    repository = open_repository(repo)

    result = identity_service().update_local(
        repository, name="  Иван Петров  ", email="ivan@example.com"
    )

    assert result.identity.local == GitIdentityValue(
        name="Иван Петров", email="ivan@example.com"
    )
    assert result.identity.global_scope == GitIdentityValue(
        name="Global User", email="global@example.com"
    )
    assert result.identity.effective == result.identity.local
    assert git(repo, "config", "--local", "--get", "user.name").strip() == (
        "Иван Петров"
    )
    assert git(repo, "config", "--local", "--get", "user.email").strip() == (
        "ivan@example.com"
    )
    # Global не изменился.
    assert git(repo, "config", "--global", "--get", "user.name").strip() == (
        "Global User"
    )
    # Критерий приёмки: значения записаны в config текущего gitdir.
    config_path = Path(
        git(repo, "rev-parse", "--absolute-git-dir").strip()
    ) / "config"
    config_text = config_path.read_text(encoding="utf-8")
    assert "Иван Петров" in config_text
    assert "ivan@example.com" in config_text


def test_global_update_changes_only_global_and_keeps_local_priority(
    isolated_global_home: Path, tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    repo = make_repo("identity-global", commits=1)
    git(repo, "config", "--local", "user.name", "Local User")
    git(repo, "config", "--local", "user.email", "local@example.com")
    repository = open_repository(repo)

    result = identity_service().update_global(
        repository, name="Global New", email="global-new@example.com"
    )

    assert result.identity.local == GitIdentityValue(
        name="Local User", email="local@example.com"
    )
    assert result.identity.global_scope == GitIdentityValue(
        name="Global New", email="global-new@example.com"
    )
    # Local продолжает иметь приоритет.
    assert result.identity.effective == result.identity.local
    assert git(repo, "config", "--global", "--get", "user.name").strip() == (
        "Global New"
    )
    # Запись ушла во временный HOME, а не в реальный конфиг пользователя.
    origins = git(
        repo, "config", "--global", "--list", "--show-origin"
    )
    assert isolated_global_home.as_posix() in origins


def test_global_update_without_local_is_effective(
    isolated_global_home: Path, tmp_path: Path, make_repo: MakeRepo
) -> None:
    repo = make_repo("identity-global-only", commits=1)

    result = identity_service().update_global(
        open_repository(repo),
        name="Only Global",
        email="only-global@example.com",
    )

    assert result.identity.local == GitIdentityValue()
    assert result.identity.global_scope == GitIdentityValue(
        name="Only Global", email="only-global@example.com"
    )
    assert result.identity.effective == result.identity.global_scope


# --- ошибки ---


def test_invalid_values_do_not_change_any_scope(
    isolated_global_home: Path, tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    repo = make_repo("identity-invalid", commits=1)
    git(repo, "config", "--local", "user.name", "Old Name")
    git(repo, "config", "--local", "user.email", "old@example.com")
    git(repo, "config", "--global", "user.name", "Global Old")
    git(repo, "config", "--global", "user.email", "global-old@example.com")
    repository = open_repository(repo)
    service = identity_service()
    before = read_identity(repo)

    with pytest.raises(IdentityValueInvalidError):
        service.update_local(repository, name="   ", email="new@example.com")
    with pytest.raises(IdentityValueInvalidError):
        service.update_local(
            repository, name="New Name", email="bad\r@example.com"
        )
    with pytest.raises(IdentityValueInvalidError):
        service.update_global(repository, name="", email="new@example.com")

    assert read_identity(repo) == before


class FailingEmailRepository(GitRepository):
    """Имитирует отказ второй записи уже после успешной первой."""

    def set_identity_value(
        self, *, scope: IdentityScope, field: IdentityField, value: str
    ) -> None:
        if field is IdentityField.EMAIL:
            raise GitCommandError(
                255,
                command=("git", "config", "--replace-all", "user.email"),
                stderr=(
                    "error: could not lock config file .git/config: "
                    "Permission denied\n"
                ),
            )
        super().set_identity_value(scope=scope, field=field, value=value)


def test_partial_write_keeps_first_field_and_rereads(
    isolated_global_home: Path, tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    repo = make_repo("identity-partial", commits=1)
    git(repo, "config", "--local", "user.email", "old@example.com")
    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> FailingEmailRepository:
        return FailingEmailRepository(runner, path)

    service = IdentityService(factory)

    with pytest.raises(IdentityWriteError) as info:
        service.update_local(
            open_repository(repo),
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
    assert error.identity.effective.name == "New Name"
    assert error.identity.effective.email == "old@example.com"
    # Первое поле осталось записанным: автоматического rollback нет.
    assert git(repo, "config", "--local", "--get", "user.name").strip() == (
        "New Name"
    )
    assert git(repo, "config", "--local", "--get", "user.email").strip() == (
        "old@example.com"
    )
    assert isinstance(error.__cause__, GitCommandError)


def test_config_write_failure_is_classified_from_real_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_repo: MakeRepo
) -> None:
    repo = make_repo("identity-config-error", commits=1)
    # Родительский каталог отсутствует: Git не может создать/заблокировать файл.
    missing = tmp_path / "missing-config-dir" / "config"
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(missing))
    repository = make_factory()(repo)

    with pytest.raises(GitCommandError) as info:
        repository.set_identity_value(
            scope=IdentityScope.GLOBAL,
            field=IdentityField.NAME,
            value="Never Written",
        )

    assert info.value.kind is GitErrorKind.CONFIG_WRITE_FAILED
    assert "could not lock config file" in info.value.stderr


# --- GUI-поток: загрузка, Local, подтверждение Global ---


def build_controller() -> RepositoryController:
    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return RepositoryController(
        repository_service=RepositoryService(factory),
        history_service=HistoryService(factory),
        branch_service=BranchService(factory),
        tag_service=TagService(factory),
        graph_service=GraphService(),
        diff_service=DiffService(factory),
        changes_service=ChangesService(factory),
        commit_service=CommitService(factory),
        operation_service=GitOperationService(factory),
        remote_service=RemoteService(factory),
        identity_service=IdentityService(factory),
        git_environment_service=GitEnvironmentService(runner),
    )


def wait_until(
    qt_app,
    predicate: Callable[[], bool],
    *,
    timeout: float = 20.0,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("условие не выполнилось за отведённое время")
        qt_app.processEvents()
        time.sleep(0.01)
    qt_app.processEvents()


def test_gui_identity_local_save_and_global_confirmation(
    qt_app,
    isolated_global_home: Path,
    tmp_path: Path,
    git: Git,
    make_repo: MakeRepo,
    monkeypatch: pytest.MonkeyPatch,
    app_settings,
) -> None:
    repo = make_repo("identity-gui", commits=1)
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(repo)
    )
    window = MainWindow(build_controller(), app_settings)
    errors: list[tuple[str, BaseException]] = []
    monkeypatch.setattr(
        window, "_show_error", lambda title, exc, **kwargs: errors.append((title, exc))
    )
    try:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and not window.workspace_page.top_bar.is_busy,
        )

        window.workspace_page.top_bar.identity_settings_button.click()
        dialog = window._identity_dialog
        assert dialog is not None
        wait_until(
            qt_app,
            lambda: dialog.identity is not None and not dialog.is_busy,
        )
        assert dialog.local_name_edit.placeholderText() == "Не задано"
        assert dialog.effective_name_edit.text() == "Не задано"

        # Local: после сохранения Effective совпадает с Local.
        dialog.local_name_edit.setText("Local GUI")
        dialog.local_email_edit.setText("local-gui@example.com")
        dialog.local_save_button.click()
        wait_until(qt_app, lambda: not dialog.is_busy)
        assert read_identity(repo).local.name == "Local GUI"
        assert read_identity(repo).effective.name == "Local GUI"
        assert dialog.effective_name_edit.text() == "Local GUI"
        assert "Local Git Identity сохранён" in dialog.status_label.text()

        # Global: отмена подтверждения не запускает запись.
        dialog.global_name_edit.setText("Global GUI")
        dialog.global_email_edit.setText("global-gui@example.com")
        monkeypatch.setattr(
            QMessageBox, "exec", lambda box: QMessageBox.StandardButton.No
        )
        dialog.global_save_button.click()
        qt_app.processEvents()
        assert read_identity(repo).global_scope == GitIdentityValue()

        # Подтверждение показывает предупреждение и записывает global config.
        confirmations: list[str] = []

        def confirm(box: QMessageBox) -> int:
            confirmations.append(box.informativeText())
            return QMessageBox.StandardButton.Yes

        monkeypatch.setattr(QMessageBox, "exec", confirm)
        dialog.global_save_button.click()
        wait_until(qt_app, lambda: not dialog.is_busy)
        assert read_identity(repo).global_scope.name == "Global GUI"
        assert confirmations
        assert "другие репозитории" in confirmations[0]
        assert read_identity(repo).local.name == "Local GUI"
        # Local по-прежнему перекрывает Global.
        assert dialog.effective_name_edit.text() == "Local GUI"
        assert "Global Git Identity сохранён" in dialog.status_label.text()
        assert errors == []
    finally:
        dialog = window._identity_dialog
        if dialog is not None:
            dialog.close()
        window.close()
