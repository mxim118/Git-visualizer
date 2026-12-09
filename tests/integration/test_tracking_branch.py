"""Создание локальной tracking branch на реальном Git и bare remote (R020-IT-04).

Сценарии используют локальный bare-репозиторий и клон с настоящим remote
``origin``: сеть не нужна, но remote-tracking refs появляются так же, как после
Fetch. Приложение не выполняет Fetch и не меняет настройки Remote, поэтому
свежие ветки на bare remote не должны становиться известны без явного Fetch.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog

from git_visualizer.application.errors import (
    BranchAlreadyExistsError,
    RemoteTrackingBranchNotFoundError,
)
from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.application.services.changes_service import ChangesService
from git_visualizer.application.services.commit_service import CommitService
from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.application.services.git_environment_service import (
    GitEnvironmentService,
    MINIMUM_GIT_VERSION,
)
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.application.services.identity_service import IdentityService
from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.application.services.remote_service import RemoteService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.application.services.tag_service import TagService
from git_visualizer.domain.models import Branch, Repository
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitErrorKind
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.dialogs.create_tracking_branch_dialog import (
    CreateTrackingBranchDialog,
)
from git_visualizer.presentation.windows.main_window import MainWindow

Git = Callable[..., str]
MakeRepo = Callable[..., Path]

FEATURE = "feature/x"
REMOTE_FEATURE = f"origin/{FEATURE}"


@pytest.fixture
def factory():
    runner = GitRunner(default_timeout=60)
    return lambda path: GitRepository(runner, path)


@pytest.fixture
def branch_service(factory) -> BranchService:
    return BranchService(factory)


@pytest.fixture
def open_repo(factory) -> Callable[[Path], Repository]:
    return lambda path: RepositoryService(factory).open_repository(path)


def rev(git: Git, repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref).strip()


def configure_author(git: Git, repo: Path) -> None:
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "commit.gpgsign", "false")


def commit_file(git: Git, repo: Path, path: str, content: str, message: str) -> str:
    configure_author(git, repo)
    (repo / path).write_text(content, encoding="utf-8")
    git(repo, "add", "--", path)
    git(repo, "commit", "-q", "-m", message)
    return rev(git, repo, "HEAD")


def snapshot(git: Git, repo: Path) -> tuple[str, str, str]:
    """HEAD, текущая ветка и все refs — для проверки неизменности состояния."""
    return (
        rev(git, repo, "HEAD"),
        git(repo, "branch", "--show-current").strip(),
        git(repo, "for-each-ref", "--format=%(refname) %(objectname)").strip(),
    )


def upstream_of(git: Git, repo: Path, branch: str) -> str:
    return git(
        repo, "for-each-ref", "--format=%(upstream)", f"refs/heads/{branch}"
    ).strip()


def by_name(branches: tuple[Branch, ...]) -> dict[str, Branch]:
    return {branch.name: branch for branch in branches}


def make_bare_remote(
    git: Git,
    make_repo: MakeRepo,
    tmp_path: Path,
    *,
    remote_name: str = "origin",
    branch_name: str = FEATURE,
    modify_file0: bool = False,
) -> tuple[Path, Path, Path, str]:
    """Bare remote с веткой ``branch_name`` и её клон.

    Возвращает ``(work, bare, seed, feature_tip)``. ``seed`` — репозиторий, из
    которого выполняются push; он позволяет менять bare remote после клона.
    """
    seed = make_repo(f"seed-{remote_name}", commits=2)
    configure_author(git, seed)
    git(seed, "switch", "-q", "-c", branch_name)
    if modify_file0:
        feature_tip = commit_file(
            git,
            seed,
            "file0.txt",
            f"{remote_name} {branch_name} version\n",
            f"feature change {remote_name}",
        )
    else:
        feature_tip = commit_file(
            git,
            seed,
            "feature.txt",
            f"{remote_name} {branch_name}\n",
            f"feature file {remote_name}",
        )
    bare = tmp_path / f"{remote_name}.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    # Ветка по умолчанию задаётся явно: клон должен получить рабочий HEAD.
    git(bare, "symbolic-ref", "HEAD", "refs/heads/main")
    git(seed, "remote", "add", remote_name, str(bare))
    git(seed, "push", "-q", remote_name, "main", branch_name)
    git(seed, "switch", "-q", "main")

    work = tmp_path / f"work-{remote_name}"
    git(tmp_path, "clone", "-q", str(bare), str(work))
    return work, bare, seed, feature_tip


def remote_config(git: Git, repo: Path) -> str:
    return git(repo, "remote", "-v")


# --- R020-IT-04: успешное создание ---


def test_create_tracking_branch_creates_current_branch_with_upstream(
    git: Git,
    make_repo: MakeRepo,
    tmp_path: Path,
    open_repo,
    branch_service,
) -> None:
    work, bare, seed, feature_tip = make_bare_remote(git, make_repo, tmp_path)
    # Новый ref на bare remote после клона: если бы приложение делало Fetch, он
    # попал бы в локальные remote-tracking refs.
    configure_author(git, seed)
    git(seed, "branch", "remote-only")
    git(seed, "push", "-q", "origin", "remote-only:remote-only")
    remotes_before = remote_config(git, work)
    main_tip = rev(git, work, "main")

    branch_service.create_tracking_branch(
        open_repo(work), REMOTE_FEATURE, "local/feature"
    )

    assert git(work, "branch", "--show-current").strip() == "local/feature"
    assert rev(git, work, "HEAD") == feature_tip
    assert rev(git, work, "main") == main_tip  # прежняя ветка не сдвинулась
    assert upstream_of(git, work, "local/feature") == (
        f"refs/remotes/origin/{FEATURE}"
    )
    assert git(work, "status", "--porcelain") == ""
    # Fetch не выполнялся: новый ref на bare remote локально неизвестен.
    assert "refs/remotes/origin/remote-only" not in git(
        work, "for-each-ref", "--format=%(refname)"
    )
    # Настройки Remote не изменились.
    assert remote_config(git, work) == remotes_before

    repository = open_repo(work)
    branches = branch_service.get_branches(repository)
    branch = by_name(branches)["local/feature"]
    assert branch.is_current
    assert branch.commit_hash == feature_tip
    assert branch.upstream == REMOTE_FEATURE
    assert by_name(branches)[REMOTE_FEATURE].commit_hash == feature_tip

    status = branch_service.get_tracking_statuses(repository, branches)[
        "local/feature"
    ]
    assert status is not None
    assert (status.ahead_count, status.behind_count) == (0, 0)


def test_create_tracking_branch_works_with_detached_head(
    git: Git, make_repo: MakeRepo, tmp_path: Path, open_repo, branch_service
) -> None:
    work, _bare, _seed, feature_tip = make_bare_remote(git, make_repo, tmp_path)
    git(work, "checkout", "-q", "--detach", "HEAD")
    repository = open_repo(work)
    assert repository.is_detached

    branch_service.create_tracking_branch(repository, REMOTE_FEATURE, "from-detached")

    assert git(work, "branch", "--show-current").strip() == "from-detached"
    assert rev(git, work, "HEAD") == feature_tip
    assert not open_repo(work).is_detached


def test_create_tracking_branch_from_backup_remote(
    git: Git, make_repo: MakeRepo, tmp_path: Path, open_repo, branch_service
) -> None:
    work, _origin_bare, _origin_seed, origin_tip = make_bare_remote(
        git, make_repo, tmp_path
    )
    _backup_work, backup_bare, _backup_seed, backup_tip = make_bare_remote(
        git, make_repo, tmp_path, remote_name="backup"
    )
    # Эталонная точка backup отличается от origin, чтобы проверка была надёжной.
    assert backup_tip != origin_tip
    git(work, "remote", "add", "backup", str(backup_bare))
    git(work, "fetch", "-q", "backup")

    branch_service.create_tracking_branch(
        open_repo(work), f"backup/{FEATURE}", "from-backup"
    )

    assert git(work, "branch", "--show-current").strip() == "from-backup"
    assert rev(git, work, "HEAD") == backup_tip
    assert upstream_of(git, work, "from-backup") == (
        f"refs/remotes/backup/{FEATURE}"
    )
    assert upstream_of(git, work, "from-backup") != (
        f"refs/remotes/origin/{FEATURE}"
    )


# --- отказы, состояние не меняется ---


def test_missing_remote_tracking_ref_is_rejected_before_git(
    git: Git, make_repo: MakeRepo, tmp_path: Path, open_repo, branch_service
) -> None:
    work, _bare, _seed, _tip = make_bare_remote(git, make_repo, tmp_path)
    before = snapshot(git, work)

    with pytest.raises(RemoteTrackingBranchNotFoundError) as info:
        branch_service.create_tracking_branch(
            open_repo(work), "origin/missing", "local/missing"
        )

    assert info.value.remote_branch == "origin/missing"
    assert snapshot(git, work) == before
    assert git(work, "status", "--porcelain") == ""


def test_existing_local_branch_name_is_rejected_without_overwriting(
    git: Git, make_repo: MakeRepo, tmp_path: Path, open_repo, branch_service
) -> None:
    work, _bare, _seed, _tip = make_bare_remote(git, make_repo, tmp_path)
    git(work, "branch", "feature/local", "main")
    before = snapshot(git, work)

    with pytest.raises(BranchAlreadyExistsError) as info:
        branch_service.create_tracking_branch(
            open_repo(work), REMOTE_FEATURE, "feature/local"
        )

    assert info.value.branch_name == "feature/local"
    assert snapshot(git, work) == before
    assert rev(git, work, "refs/heads/feature/local") == rev(git, work, "main")


@pytest.mark.parametrize(
    "local_name",
    ["bad name", "bad..name", "HEAD", "trailing.", "feature/", "feature.lock"],
)
def test_invalid_tracking_branch_name_is_rejected_by_git(
    git: Git,
    make_repo: MakeRepo,
    tmp_path: Path,
    open_repo,
    branch_service,
    local_name: str,
) -> None:
    work, _bare, _seed, _tip = make_bare_remote(git, make_repo, tmp_path)
    before = snapshot(git, work)

    with pytest.raises(GitCommandError) as info:
        branch_service.create_tracking_branch(
            open_repo(work), REMOTE_FEATURE, local_name
        )

    assert info.value.kind is GitErrorKind.INVALID_BRANCH_NAME
    assert snapshot(git, work) == before


@pytest.mark.parametrize("local_name", ["", "   ", "-bad", "feature@{1}"])
def test_obviously_invalid_tracking_branch_name_is_rejected_without_git(
    git: Git,
    make_repo: MakeRepo,
    tmp_path: Path,
    open_repo,
    branch_service,
    local_name: str,
) -> None:
    work, _bare, _seed, _tip = make_bare_remote(git, make_repo, tmp_path)
    before = snapshot(git, work)

    with pytest.raises(ValueError):
        branch_service.create_tracking_branch(
            open_repo(work), REMOTE_FEATURE, local_name
        )

    assert snapshot(git, work) == before


def test_dirty_worktree_refuses_switch_and_keeps_changes(
    git: Git, make_repo: MakeRepo, tmp_path: Path, open_repo, branch_service
) -> None:
    # Remote-ветка меняет file0.txt; локально тот же файл изменён и не закоммичен.
    work, _bare, _seed, _tip = make_bare_remote(
        git, make_repo, tmp_path, modify_file0=True
    )
    (work / "file0.txt").write_text("dirty worktree\n", encoding="utf-8")
    before = snapshot(git, work)
    status_before = git(work, "status", "--porcelain")
    assert status_before.splitlines() == [" M file0.txt"]

    with pytest.raises(GitCommandError) as info:
        branch_service.create_tracking_branch(
            open_repo(work), REMOTE_FEATURE, "local/feature"
        )

    assert info.value.kind is GitErrorKind.DIRTY_WORKTREE
    assert snapshot(git, work) == before
    assert git(work, "status", "--porcelain") == status_before
    assert (work / "file0.txt").read_text(encoding="utf-8") == "dirty worktree\n"
    # Никаких stash/reset/discard: ветка не создана, stash-записей нет.
    assert "refs/heads/local/feature" not in git(
        work, "for-each-ref", "--format=%(refname)"
    )
    assert git(work, "stash", "list") == ""


# --- минимальная версия Git (ТЗ 25.1, 28.4) ---


def test_tracking_branch_scenario_on_git_2_23(
    git: Git, make_repo: MakeRepo, tmp_path: Path, open_repo, branch_service
) -> None:
    """Сценарий на минимальной поддерживаемой версии Git 2.23.

    Проверка выполняется только там, где действительно установлен Git 2.23:
    на более новых версиях тест пропускается, а совместимость подтверждается
    ручной проверкой по ТЗ 28.4.
    """
    environment = GitEnvironmentService(GitRunner()).check()
    assert MINIMUM_GIT_VERSION == (2, 23)
    if environment.version[:2] != MINIMUM_GIT_VERSION:
        pytest.skip(
            f"Installed Git {environment.version_text}; runs only on "
            f"Git {environment.minimum_text}"
        )

    work, _bare, _seed, feature_tip = make_bare_remote(git, make_repo, tmp_path)
    branch_service.create_tracking_branch(
        open_repo(work), REMOTE_FEATURE, "on-2-23"
    )

    assert git(work, "branch", "--show-current").strip() == "on-2-23"
    assert rev(git, work, "HEAD") == feature_tip
    assert upstream_of(git, work, "on-2-23") == f"refs/remotes/origin/{FEATURE}"


# --- GUI-поток: контекстное меню, окно, обновление HEAD/веток/графа ---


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
    timeout: float = 15.0,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("условие не выполнилось за отведённое время")
        qt_app.processEvents()
        time.sleep(0.01)
    qt_app.processEvents()


def open_window(
    qt_app,
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings,
) -> MainWindow:
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )
    window = MainWindow(build_controller(), settings)
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    return window


def test_gui_creates_tracking_branch_from_context_menu_and_refreshes(
    qt_app,
    git: Git,
    make_repo: MakeRepo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_settings,
) -> None:
    work, _bare, _seed, feature_tip = make_bare_remote(git, make_repo, tmp_path)
    window = open_window(qt_app, work, monkeypatch, app_settings)
    panel = window.workspace_page.branches_panel
    seen: list[object] = []
    try:
        # До выбора remote-tracking ветки действие недоступно с причиной.
        assert not panel.track_branch_action.isEnabled()
        assert "Выберите remote-tracking" in panel.track_branch_action.toolTip()

        assert panel.select_branch(REMOTE_FEATURE, remote=True)
        assert panel.track_branch_action.isEnabled()

        def fill_dialog() -> None:
            dialog = qt_app.activeModalWidget()
            seen.append(dialog)
            if not isinstance(dialog, CreateTrackingBranchDialog):
                return
            # Короткое имя remote branch предложено по умолчанию и редактируемо.
            assert dialog.name_edit.text() == FEATURE
            dialog.name_edit.setText("local/feature")
            dialog.accept()

        QTimer.singleShot(0, fill_dialog)
        panel.track_branch_action.trigger()

        assert len(seen) == 1
        assert isinstance(seen[0], CreateTrackingBranchDialog)

        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.workspace_data.repository.current_branch
            == "local/feature",
        )

        data = window.workspace_page.workspace_data
        assert data is not None
        assert data.repository.head_commit == feature_tip
        branch = next(
            branch
            for branch in data.branches
            if branch.name == "local/feature"
        )
        assert branch.is_current
        assert branch.upstream == REMOTE_FEATURE
        assert data.tracking_statuses["local/feature"] is not None
        assert (
            data.tracking_statuses["local/feature"].ahead_count,
            data.tracking_statuses["local/feature"].behind_count,
        ) == (0, 0)
        # Граф и refs перечитаны: метка новой ветки на вершине remote-ветки.
        assert any(
            label.name == "local/feature"
            for label in data.ref_labels[feature_tip]
        )
        assert window.workspace_page.top_bar.branch_tracking_label.text() == (
            "Ahead 0 / Behind 0"
        )
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Локальная ветка «local/feature» создана и отслеживает "
            "«origin/feature/x».",
        )
        wait_until(qt_app, lambda: not window.workspace_page.changes_panel.changes)
    finally:
        window.close()
