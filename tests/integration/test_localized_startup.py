"""Fresh application entry processes sharing only an isolated INI preference store."""
from pathlib import Path
import os
import subprocess
import sys

import git_visualizer

DRIVE = r"""
import os, re, sys, time, traceback
from pathlib import Path
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractButton, QComboBox, QLabel, QLineEdit, QWidget
from git_visualizer import main as entry
from git_visualizer.localization import active_language, tr
from git_visualizer.presentation.settings import AppSettings
from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog

folder, expected, theme, target, target_theme = sys.argv[1:]
QSettings.setDefaultFormat(QSettings.Format.IniFormat)
for scope in (QSettings.Scope.UserScope, QSettings.Scope.SystemScope):
    QSettings.setPath(QSettings.Format.IniFormat, scope, folder)
os.environ["GIT_VISUALIZER_LOG_DIR"] = folder
app_factory = entry.build_main_window
failures = []
cyrillic = re.compile(r"[А-Яа-яЁё]")

def wait(predicate, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        if predicate():
            return
        QTest.qWait(20)
    assert predicate(), "startup or settings timeout"

def scan(root):
    values = []
    for widget in root.findChildren(QWidget):
        if not isinstance(widget, (QLabel, QAbstractButton, QLineEdit, QComboBox)) or not widget.isVisible():
            continue
        if isinstance(widget, QLineEdit):
            values.append(widget.placeholderText())
        elif isinstance(widget, QComboBox):
            values.extend(widget.itemText(i) for i in range(widget.count()))
        else:
            values.append(widget.text())
        values.extend((widget.toolTip(), widget.accessibleName()))
    for action in root.findChildren(QAction):
        if action.isVisible():
            values.extend((action.text(), action.toolTip()))
    return [value for value in values if cyrillic.search(value) and value != "Русский"]

def drive(window):
    try:
        assert active_language() == expected
        assert window._settings.language() == expected
        assert window._settings.theme() == theme
        assert window.actions["settings"].text() == tr("Настройки…")
        window.resize(740, 670)
        wait(lambda: window.isVisible())
        assert window.width() <= 752, window.width()
        if expected == "en":
            assert not scan(window), scan(window)
        assert window.grab().save(str(Path(folder) / f"{expected}-{theme}-start.png"))
        if target != "-":
            def dialog_drive():
                dialog = QApplication.activeModalWidget()
                if not isinstance(dialog, SettingsDialog):
                    QTimer.singleShot(20, dialog_drive)
                    return
                try:
                    assert dialog.windowTitle() == tr("Настройки")
                    assert dialog.selected_language() == expected
                    if expected == "en":
                        assert not scan(dialog), scan(dialog)
                    dialog.appearance_button.click()
                    if expected == "en":
                        assert not scan(dialog), scan(dialog)
                    assert dialog.grab().save(str(Path(folder) / f"{expected}-{theme}-settings.png"))
                    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData(target))
                    dialog.theme_combo.setCurrentIndex(dialog.theme_combo.findData(target_theme))
                    dialog.save_button.click()
                    wait(lambda: not dialog.applying)
                    assert dialog.isVisible()
                    assert dialog.pages.currentIndex() == 1
                    assert AppSettings.from_default().language() == target
                    assert AppSettings.from_default().theme() == target_theme
                    assert active_language() == expected
                    assert dialog.windowTitle() == tr("Настройки")
                    assert dialog.apply_status.text() == tr("Настройки сохранены. Новый язык применится при следующем запуске.")
                    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData(expected))
                    dialog.reject()
                    assert AppSettings.from_default().language() == target
                except BaseException:
                    failures.append(traceback.format_exc())
                    if not dialog.applying:
                        dialog.reject()
                    else:
                        dialog.finish_apply(saved=False)
                        dialog.reject()
            QTimer.singleShot(0, dialog_drive)
            window.actions["settings"].trigger()
            assert not failures, failures
        else:
            assert window.grab().save(str(Path(folder) / f"{expected}-{theme}-final.png"))
        print("ENTRY_OK", expected, theme, target, flush=True)
    except BaseException:
        failures.append(traceback.format_exc())
    finally:
        try:
            wait(lambda: not window.runner.active_tasks())
            window.close()
        except BaseException:
            failures.append(traceback.format_exc())
            QApplication.exit(1)
        if failures:
            print("\n".join(failures), file=sys.stderr, flush=True)
            QApplication.exit(1)

def factory(*args, **kwargs):
    window = app_factory(*args, **kwargs)
    QTimer.singleShot(0, lambda: drive(window))
    return window

entry.build_main_window = factory
result = entry.main()
sys.exit(1 if failures else result)
"""


def test_fresh_entry_language_switch_round_trip(tmp_path):
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONPATH"] = str(Path(git_visualizer.__file__).resolve().parents[1])
    env["PYTHONUTF8"] = "1"
    for language, theme, target, target_theme in (
        ("ru", "light", "en", "dark"),
        ("en", "dark", "ru", "dark"),
        ("ru", "dark", "en", "light"),
        ("en", "light", "-", "-"),
    ):
        result = subprocess.run(
            [sys.executable, "-B", "-c", DRIVE, str(tmp_path), language, theme, target, target_theme],
            env=env, text=True, capture_output=True, timeout=70,
        )
        assert result.returncode == 0, (language, theme, result.stdout, result.stderr)
        assert f"ENTRY_OK {language} {theme} {target}" in result.stdout
