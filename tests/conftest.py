import os
from pathlib import Path

# Тесты не должны открывать реальные окна: без дисплея (CI, Linux без X11)
# Qt иначе не запустится. Значение можно переопределить переменной окружения.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="session")
def qt_app():
    """Единственный QApplication на всю тестовую сессию."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def app_settings(tmp_path: Path):
    """Настройки во временном INI-файле: тесты не трогают настройки пользователя."""
    from PySide6.QtCore import QSettings

    from git_visualizer.presentation.settings import AppSettings

    storage = QSettings(
        str(tmp_path / "git-visualizer-settings.ini"),
        QSettings.Format.IniFormat,
    )
    return AppSettings(storage)


@pytest.fixture(autouse=True)
def release_closed_test_windows(request):
    """Release only this test's already closed and drained application owners.

    The session QApplication deliberately outlives each fixture. A successful
    close hides a QWidget but does not delete the native object; retaining
    prior owners until the full suite ends is not a user-session lifecycle.
    Never force-close a visible/refused/busy window or discard a Git action.
    """
    if "qt_app" not in request.fixturenames:
        yield
        return
    app = request.getfixturevalue("qt_app")
    from PySide6.QtCore import QCoreApplication, QEvent
    from shiboken6 import getCppPointer, isValid
    from git_visualizer.presentation.windows.main_window import MainWindow
    from git_visualizer.presentation.windows.tabbed_main_window import TabbedMainWindow
    before = {getCppPointer(w)[0] for w in app.topLevelWidgets() if isValid(w)}
    yield
    for widget in app.topLevelWidgets():
        if not isValid(widget) or getCppPointer(widget)[0] in before or widget.isVisible():
            continue
        if isinstance(widget, TabbedMainWindow):
            if widget._accepted_close and not widget.runner.active_tasks():
                widget.deleteLater()
        elif isinstance(widget, MainWindow) and widget._tab_host is None:
            if getattr(widget, "_closing", False) and not widget.controller.active_task_names():
                widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.fixture(autouse=True)
def close_waits_without_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Тесты не упираются в модальный вопрос при закрытии главного окна.

    По умолчанию выбирается «Дождаться»: так закрытие ведёт себя как раньше
    (ждало фоновые задачи), но тест не блокируется диалогом. Тесты закрытия в
    ``tests/unit/test_main_window.py`` переопределяют метод на экземпляре окна.
    """
    from git_visualizer.presentation.windows.main_window import MainWindow

    monkeypatch.setattr(
        MainWindow,
        "_confirm_close_with_active_tasks",
        lambda self, tasks: True,
    )
