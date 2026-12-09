"""Upstream и Ahead/Behind на реальных временных репозиториях (R020-IT-05–07).

Сценарии не используют сеть и ``git clone``: remote-tracking refs создаются
``git update-ref``, а remote настраивается ``git remote add`` на несуществующий
путь. Это те же refs, что появляются после Fetch, но без внешнего транспорта.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFileDialog

from git_visualizer.application.errors import (
    BranchNotFoundError,
    UpstreamBranchNotFoundError,
    UpstreamNotConfiguredError,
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
from git_visualizer.domain.models import Branch, Repository
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.dialogs.upstream_dialog import UpstreamDialog
from git_visualizer.presentation.windows.main_window import MainWindow

Git = Callable[..., str]
MakeRepo = Callable[..., Path]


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


def by_name(branches: tuple[Branch, ...]) -> dict[str, Branch]:
    return {branch.name: branch for branch in branches}


def configure_remote(git: Git, repo: Path, tmp_path: Path, name: str = "origin") -> None:
    git(repo, "remote", "add", name, str(tmp_path / f"{name}.git"))


def empty_commit(git: Git, repo: Path, message: str) -> str:
    git(
        repo,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "--allow-empty", "-m", message,
    )
    return rev(git, repo, "HEAD")


def snapshot(git: Git, repo: Path) -> tuple[str, str, str]:
    """HEAD, текущая ветка и все refs — для проверки неизменности состояния."""
    return (
        rev(git, repo, "HEAD"),
        git(repo, "branch", "--show-current").strip(),
        git(repo, "for-each-ref", "--format=%(refname) %(objectname)").strip(),
    )


def make_upstream_repo(
    make_repo: MakeRepo, git: Git, tmp_path: Path, *, commits: int = 3
) -> Path:
    repo = make_repo("upstream", commits=commits)
    configure_remote(git, repo, tmp_path)
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD~1")
    return repo


# --- назначение и снятие upstream (R020-IT-05) ---


def test_set_upstream_for_non_current_branch_changes_only_tracking_config(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    git(repo, "branch", "dev", "HEAD~2")
    before = snapshot(git, repo)
    status_before = git(repo, "status", "--porcelain")

    branch_service.set_upstream(open_repo(repo), "dev", "origin/main")

    assert snapshot(git, repo) == before  # HEAD, текущая ветка и refs не изменились
    assert git(repo, "status", "--porcelain") == status_before == ""
    branches = by_name(branch_service.get_branches(open_repo(repo)))
    assert branches["dev"].upstream == "origin/main"
    assert branches["main"].upstream is None


def test_set_and_unset_upstream_for_current_branch(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    repository = open_repo(repo)
    head_before = rev(git, repo, "HEAD")

    branch_service.set_upstream(repository, "main", "origin/main")

    (main,) = (
        branch
        for branch in branch_service.get_branches(open_repo(repo))
        if branch.name == "main"
    )
    assert main.upstream == "origin/main"
    assert main.is_current
    assert rev(git, repo, "HEAD") == head_before
    assert git(repo, "config", "--get", "branch.main.merge").strip() == (
        "refs/heads/main"
    )

    branch_service.unset_upstream(open_repo(repo), "main")

    branches = by_name(branch_service.get_branches(open_repo(repo)))
    assert branches["main"].upstream is None
    assert branches["main"].commit_hash == head_before
    assert rev(git, repo, "HEAD") == head_before
    assert git(repo, "branch", "--show-current").strip() == "main"


def test_upstream_operations_work_with_detached_head(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    git(repo, "checkout", "-q", "--detach", "HEAD~2")
    detached_at = rev(git, repo, "HEAD")
    repository = open_repo(repo)
    assert repository.is_detached

    branch_service.set_upstream(repository, "main", "origin/main")

    branches = by_name(branch_service.get_branches(open_repo(repo)))
    assert branches["main"].upstream == "origin/main"
    # HEAD не переключился: detached-состояние сохранилось.
    assert git(repo, "branch", "--show-current").strip() == ""
    assert rev(git, repo, "HEAD") == detached_at

    branch_service.unset_upstream(open_repo(repo), "main")

    assert by_name(branch_service.get_branches(open_repo(repo)))["main"].upstream is None
    assert git(repo, "branch", "--show-current").strip() == ""
    assert rev(git, repo, "HEAD") == detached_at


def test_set_upstream_with_several_remotes(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    configure_remote(git, repo, tmp_path, "backup")
    git(repo, "update-ref", "refs/remotes/backup/main", "HEAD")
    git(repo, "branch", "dev", "HEAD~1")
    repository = open_repo(repo)

    branch_service.set_upstream(repository, "dev", "backup/main")

    branches = by_name(branch_service.get_branches(open_repo(repo)))
    assert branches["dev"].upstream == "backup/main"
    assert branches["dev"].upstream != "origin/main"

    branch_service.set_upstream(open_repo(repo), "dev", "origin/main")

    assert by_name(branch_service.get_branches(open_repo(repo)))["dev"].upstream == (
        "origin/main"
    )


def test_set_upstream_with_ambiguous_short_branch_name(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    # Локальная ветка origin/main рядом с remote-tracking origin/main делает
    # короткое имя неоднозначным для rev-list; установка и подсчёт обязаны
    # использовать полный ref.
    repo = make_upstream_repo(make_repo, git, tmp_path)
    git(repo, "branch", "origin/main", "HEAD~1")
    repository = open_repo(repo)

    branch_service.set_upstream(repository, "main", "origin/main")

    branches = branch_service.get_branches(open_repo(repo))
    main = by_name(branches)["main"]
    assert main.upstream == "origin/main"
    # Настроенный upstream полный, но сокращённая форма неоднозначна.
    assert git(
        repo, "for-each-ref", "--format=%(upstream:short)", "refs/heads/main"
    ).strip() == "remotes/origin/main"
    # Обе ветки с именем origin/main остаются в списке и не смешиваются.
    assert [
        (branch.name, branch.is_remote)
        for branch in branches
        if branch.name == "origin/main"
    ] == [("origin/main", False), ("origin/main", True)]

    statuses = branch_service.get_tracking_statuses(open_repo(repo), branches)
    # upstream — HEAD~1, локальная main — HEAD: впереди на 1, позади на 0.
    assert statuses["main"] is not None
    assert statuses["main"].ahead_count == 1
    assert statuses["main"].behind_count == 0


# --- Ahead / Behind (R020-IT-06/07) ---


def test_ahead_behind_zero_zero(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_repo("zero", commits=2)
    configure_remote(git, repo, tmp_path)
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    repository = open_repo(repo)
    branch_service.set_upstream(repository, "main", "origin/main")

    branches = branch_service.get_branches(open_repo(repo))
    statuses = branch_service.get_tracking_statuses(open_repo(repo), branches)

    status = statuses["main"]
    assert status is not None
    assert (status.ahead_count, status.behind_count) == (0, 0)


def test_ahead_behind_diverged_counts_and_column_order(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_repo("diverged", commits=1)
    base = rev(git, repo, "HEAD")
    configure_remote(git, repo, tmp_path)
    # Три коммита, которых нет в локальной main.
    git(repo, "switch", "-q", "-c", "remote-tip")
    remote_head = base
    for number in range(3):
        remote_head = empty_commit(git, repo, f"remote {number}")
    # Два коммита локальной main, которых нет в upstream.
    git(repo, "switch", "-q", "main")
    for number in range(2):
        local_head = empty_commit(git, repo, f"local {number}")
    git(repo, "update-ref", "refs/remotes/origin/main", remote_head)
    repository = open_repo(repo)
    branch_service.set_upstream(repository, "main", "origin/main")

    branches = branch_service.get_branches(open_repo(repo))
    statuses = branch_service.get_tracking_statuses(open_repo(repo), branches)

    status = statuses["main"]
    assert status is not None
    assert status.upstream == "origin/main"
    assert status.local_branch == "main"
    assert (status.ahead_count, status.behind_count) == (2, 3)
    # Оракул: левая колонка rev-list — Behind, правая — Ahead.
    left, right = git(
        repo,
        "rev-list",
        "--left-right",
        "--count",
        "refs/remotes/origin/main...refs/heads/main",
    ).split()
    assert (status.behind_count, status.ahead_count) == (int(left), int(right))
    assert rev(git, repo, "HEAD") == local_head


def test_no_upstream_and_gone_upstream_are_not_zero(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    git(repo, "branch", "plain", "HEAD~2")
    repository = open_repo(repo)

    # Нет upstream: записи нет, Branch.upstream пуст.
    branches = branch_service.get_branches(repository)
    assert branch_service.get_tracking_statuses(repository, branches) == {}
    assert by_name(branches)["plain"].upstream is None

    # Upstream настроен, затем его remote-tracking ref удалён («gone»).
    branch_service.set_upstream(repository, "plain", "origin/main")
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    branches = branch_service.get_branches(open_repo(repo))

    assert by_name(branches)["plain"].upstream == "origin/main"
    assert branch_service.get_tracking_statuses(open_repo(repo), branches) == {}


# --- отказы до/во время Git ---


def test_set_upstream_to_missing_ref_keeps_previous_configuration(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    git(repo, "branch", "dev", "HEAD~2")
    repository = open_repo(repo)
    branch_service.set_upstream(repository, "dev", "origin/main")

    with pytest.raises(UpstreamBranchNotFoundError):
        branch_service.set_upstream(open_repo(repo), "dev", "origin/missing")

    assert by_name(branch_service.get_branches(open_repo(repo)))["dev"].upstream == (
        "origin/main"
    )
    assert git(repo, "status", "--porcelain") == ""


def test_unset_upstream_without_configuration_keeps_state(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    before = snapshot(git, repo)

    with pytest.raises(UpstreamNotConfiguredError):
        branch_service.unset_upstream(open_repo(repo), "main")

    assert snapshot(git, repo) == before
    assert by_name(branch_service.get_branches(open_repo(repo)))["main"].upstream is None


def test_upstream_for_missing_local_branch_is_rejected(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    before = snapshot(git, repo)

    with pytest.raises(BranchNotFoundError):
        branch_service.set_upstream(open_repo(repo), "gone", "origin/main")
    with pytest.raises(BranchNotFoundError):
        branch_service.unset_upstream(open_repo(repo), "gone")

    assert snapshot(git, repo) == before


def test_upstream_does_not_touch_working_tree(
    make_repo: MakeRepo, git: Git, tmp_path: Path, open_repo, branch_service
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    (repo / "file0.txt").write_text("dirty\n", encoding="utf-8")
    status_before = git(repo, "status", "--porcelain")

    branch_service.set_upstream(open_repo(repo), "main", "origin/main")
    branch_service.unset_upstream(open_repo(repo), "main")

    assert git(repo, "status", "--porcelain") == status_before == " M file0.txt\n"
    assert (repo / "file0.txt").read_text(encoding="utf-8") == "dirty\n"


# --- GUI-поток: панель веток, окно upstream, фоновые задачи ---


def build_gui_controller() -> RepositoryController:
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


def open_upstream_window(
    qt_app,
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings,
) -> MainWindow:
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )
    window = MainWindow(build_gui_controller(), settings)
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    return window


def choose_in_upstream_dialog(
    qt_app, window: MainWindow, *, upstream: str | None, unset: bool
) -> None:
    def choose() -> None:
        # Именно активное модальное окно: закрытые окна прошлых операций остаются
        # дочерними виджетами и findChild вернул бы устаревшее.
        dialog = qt_app.activeModalWidget()
        if not isinstance(dialog, UpstreamDialog):
            visible = [
                child
                for child in window.findChildren(UpstreamDialog)
                if child.isVisible()
            ]
            dialog = visible[-1] if visible else None
        if dialog is None:
            return
        if unset:
            assert dialog.unset_button.isEnabled()
            dialog.unset_button.click()
            return
        assert upstream is not None
        index = dialog.upstream_combo.findText(upstream)
        assert index >= 0
        dialog.upstream_combo.setCurrentIndex(index)
        dialog.set_button.click()

    QTimer.singleShot(0, choose)


def upstream_of(git: Git, repo: Path, branch: str) -> str:
    return git(
        repo, "for-each-ref", "--format=%(upstream)", f"refs/heads/{branch}"
    ).strip()


def branch_item(panel, name: str):
    for index in range(panel.tree.topLevelItemCount()):
        group = panel.tree.topLevelItem(index)
        for child_index in range(group.childCount()):
            item = group.child(child_index)
            branch = item.data(0, Qt.ItemDataRole.UserRole)
            if branch is not None and branch.name == name:
                return item
    return None


def test_gui_sets_and_unsets_upstream_for_selected_non_current_branch(
    qt_app,
    make_repo: MakeRepo,
    git: Git,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_settings,
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    git(repo, "branch", "dev", "HEAD~2")
    head_before = rev(git, repo, "HEAD")
    window = open_upstream_window(qt_app, repo, monkeypatch, app_settings)
    panel = window.workspace_page.branches_panel
    try:
        assert panel.select_branch("dev")
        choose_in_upstream_dialog(
            qt_app, window, upstream="origin/main", unset=False
        )
        panel.upstream_action.trigger()

        wait_until(
            qt_app,
            lambda: upstream_of(git, repo, "dev") == "refs/remotes/origin/main",
        )
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and any(
                branch.name == "dev" and branch.upstream == "origin/main"
                for branch in window.workspace_page.workspace_data.branches
            ),
        )
        # Операция не переключила HEAD и не изменила текущую ветку.
        assert rev(git, repo, "HEAD") == head_before
        assert git(repo, "branch", "--show-current").strip() == "main"
        assert git(repo, "status", "--porcelain") == ""

        data = window.workspace_page.workspace_data
        assert data is not None
        status = data.tracking_statuses["dev"]
        assert status is not None
        assert (status.ahead_count, status.behind_count) == (0, 1)

        # Выбор после перезагрузки списка сбрасывается: выбираем ветку заново.
        assert panel.select_branch("dev")
        item = branch_item(panel, "dev")
        assert item is not None
        # Ahead/Behind в списке не отображаются — только в верхней панели.
        assert "Ahead" not in item.text(0)
        assert "Ahead" not in item.toolTip(0)
        assert "Отслеживает: origin/main" in item.toolTip(0)

        choose_in_upstream_dialog(qt_app, window, upstream=None, unset=True)
        panel.upstream_action.trigger()

        wait_until(qt_app, lambda: upstream_of(git, repo, "dev") == "")
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and all(
                branch.upstream is None
                for branch in window.workspace_page.workspace_data.branches
                if branch.name == "dev"
            ),
        )
        assert rev(git, repo, "HEAD") == head_before
        assert git(repo, "branch", "--show-current").strip() == "main"
        assert "refs/heads/dev" in git(
            repo, "for-each-ref", "--format=%(refname)"
        )
    finally:
        window.close()


def test_gui_top_bar_shows_ahead_behind_for_current_branch(
    qt_app,
    make_repo: MakeRepo,
    git: Git,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_settings,
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    window = open_upstream_window(qt_app, repo, monkeypatch, app_settings)
    panel = window.workspace_page.branches_panel
    try:
        assert window.workspace_page.top_bar.branch_tracking_label.text() == (
            "Нет upstream"
        )
        assert panel.select_branch("main")
        choose_in_upstream_dialog(
            qt_app, window, upstream="origin/main", unset=False
        )
        panel.upstream_action.trigger()

        wait_until(
            qt_app,
            lambda: upstream_of(git, repo, "main") == "refs/remotes/origin/main",
        )
        wait_until(
            qt_app,
            lambda: window.workspace_page.top_bar.branch_tracking_label.text()
            == "Ahead 1 / Behind 0",
        )
        label = window.workspace_page.top_bar.branch_tracking_label
        assert "origin/main" in label.toolTip()
        assert "последнего Fetch" in label.toolTip()
        assert window.workspace_page.top_bar.branch_label.text() == "Ветка: main"
    finally:
        window.close()


def test_gui_upstream_works_with_detached_head(
    qt_app,
    make_repo: MakeRepo,
    git: Git,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_settings,
) -> None:
    repo = make_upstream_repo(make_repo, git, tmp_path)
    git(repo, "checkout", "-q", "--detach", "HEAD~2")
    detached_at = rev(git, repo, "HEAD")
    window = open_upstream_window(qt_app, repo, monkeypatch, app_settings)
    panel = window.workspace_page.branches_panel
    try:
        assert window.workspace_page.workspace_data is not None
        assert window.workspace_page.workspace_data.repository.is_detached
        # Нет текущей ветки — нет и её Ahead/Behind в верхней панели.
        assert window.workspace_page.top_bar.branch_tracking_label.isHidden()

        # Ни одна ветка не текущая: upstream назначается выбранной ветке.
        assert panel.select_branch("main")
        assert panel.upstream_action.isEnabled()
        choose_in_upstream_dialog(
            qt_app, window, upstream="origin/main", unset=False
        )
        panel.upstream_action.trigger()

        wait_until(
            qt_app,
            lambda: upstream_of(git, repo, "main") == "refs/remotes/origin/main",
        )
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and any(
                branch.name == "main" and branch.upstream == "origin/main"
                for branch in window.workspace_page.workspace_data.branches
            ),
        )
        assert git(repo, "branch", "--show-current").strip() == ""
        assert rev(git, repo, "HEAD") == detached_at

        assert panel.select_branch("main")
        assert panel.upstream_action.isEnabled()
        choose_in_upstream_dialog(qt_app, window, upstream=None, unset=True)
        panel.upstream_action.trigger()

        wait_until(qt_app, lambda: upstream_of(git, repo, "main") == "")
        assert git(repo, "branch", "--show-current").strip() == ""
        assert rev(git, repo, "HEAD") == detached_at
    finally:
        window.close()
