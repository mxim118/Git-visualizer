"""Точка входа и composition root приложения Git Visualizer.

Здесь создаются инфраструктурные объекты и Application Services; Presentation
получает готовый контроллер и не зависит от Infrastructure напрямую.
"""

import sys

# PyInstaller executes this entry script too. An internal helper must never
# initialize Qt, logging, settings, or a second application window.
if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--internal-git-helper":
    from git_visualizer.infrastructure.git.replay_helper import main as helper_main
    sys.exit(helper_main())

from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from git_visualizer import __file__ as package_file, __version__
from git_visualizer.application.ports import GitRepositoryFactory
from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.application.services.changes_service import ChangesService
from git_visualizer.application.services.commit_service import CommitService
from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.application.services.git_environment_service import (
    GitEnvironmentService,
)
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.application.services.local_refresh_service import LocalRefreshService
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.application.services.snapshot_service import SnapshotService
from git_visualizer.application.services.identity_service import IdentityService
from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.application.services.remote_service import RemoteService
from git_visualizer.application.services.tag_service import TagService
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.logging_setup import setup_logging
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.settings import AppSettings
from git_visualizer.presentation.windows.tabbed_main_window import TabbedMainWindow
from git_visualizer.presentation.workers.task_runner import TaskRunner, TaskRunnerScope


def build_repository_controller(*, runner: GitRunner | None = None,
                                task_runner: TaskRunnerScope | None = None) -> RepositoryController:
    """Создаёт контроллер с настоящими Git-сервисами."""
    runner = runner or GitRunner()

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    git_repository_factory: GitRepositoryFactory = factory
    return RepositoryController(
        repository_service=RepositoryService(git_repository_factory),
        history_service=HistoryService(git_repository_factory),
        snapshot_service=SnapshotService(git_repository_factory),
        branch_service=BranchService(git_repository_factory),
        tag_service=TagService(git_repository_factory),
        graph_service=GraphService(),
        local_refresh_service=LocalRefreshService(git_repository_factory),
        diff_service=DiffService(git_repository_factory),
        changes_service=ChangesService(git_repository_factory),
        commit_service=CommitService(git_repository_factory),
        operation_service=GitOperationService(git_repository_factory),
        remote_service=RemoteService(git_repository_factory),
        identity_service=IdentityService(git_repository_factory),
        git_environment_service=GitEnvironmentService(runner),
        task_runner=task_runner,
    )


def build_main_window(settings: AppSettings | None = None) -> TabbedMainWindow:
    """One pool and shared Git process runner for all repository contexts."""
    from git_visualizer.presentation.theme import apply_theme
    from git_visualizer.presentation.language import install_language
    settings = settings or AppSettings.from_default()
    install_language(QApplication.instance(), settings.language())
    apply_theme(settings.theme(), settings.accent())
    tasks = TaskRunner()
    git = GitRunner()
    window = TabbedMainWindow(
        lambda: build_repository_controller(runner=git, task_runner=tasks.scope()),
        settings, tasks, journal=git.journal,
    )
    tasks.setParent(window)
    return window


def main() -> int:
    """Создаёт QApplication, показывает главное окно и запускает цикл событий."""
    # Журнал Git настраивается до окна и до первых Git-команд. Ошибка создания
    # файла не мешает запуску: setup_logging сообщает о ней и продолжает работу.
    setup_logging()

    app = QApplication(sys.argv)
    # Организация и приложение задают платформенное место хранения QSettings.
    app.setOrganizationName("GitVisualizer")
    app.setApplicationName("GitVisualizer")
    app.setApplicationVersion(__version__)
    app.setWindowIcon(QIcon(str(Path(package_file).parent / "assets" / "GitVisualizer.ico")))

    window = build_main_window()
    window.show()

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
