"""Actual Qt popup geometry, semantic actions and Save-in-place lifecycle."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog
from git_visualizer.presentation.theme import apply_theme
from git_visualizer.presentation.widgets.action_menu import ActionMenu


@pytest.mark.parametrize(("theme", "accent"), [("dark", "purple"), ("light", "teal")])
def test_popups_preserve_actions_and_round_real_corners(qt_app, theme, accent):
    old_theme = qt_app.property("gitVisualTheme") or "light"
    old_accent = qt_app.property("gitVisualAccent") or "purple"
    apply_theme(theme, accent)
    menu, native = ActionMenu(), QMenu()
    fired = []
    try:
        regular = menu.command("Open", glyph="open")
        delete = menu.command("Delete", glyph="trash", danger=True)
        delete.setEnabled(False)
        regular.triggered.connect(lambda: fired.append("open"))
        delete.triggered.connect(lambda: fired.append("delete"))
        assert delete.property("menuDanger") and not delete.icon().isNull()
        menu.popup(QPoint(50, 50))
        qt_app.processEvents()
        assert menu.windowFlags() & Qt.WindowType.NoDropShadowWindowHint
        assert menu.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        image = menu.grab().toImage()
        assert not image.isNull() and image.hasAlphaChannel()
        assert all(image.pixelColor(x, y).alpha() == 0 for x, y in (
            (0, 0), (image.width()-1, 0), (0, image.height()-1),
            (image.width()-1, image.height()-1)))
        menu.setActiveAction(regular)
        QTest.keyClick(menu, Qt.Key.Key_Return)
        assert fired == ["open"] and not menu.isVisible()
        native.addAction("Copy")
        native.popup(QPoint(50, 50))
        qt_app.processEvents()
        assert native.property("quietRoundedPopup")
        assert not native.mask().contains(QPoint(0, 0))
        assert native.mask().contains(native.rect().center())
        QTest.keyClick(native, Qt.Key.Key_Escape)
        assert not native.isVisible()
    finally:
        native.close()
        menu.close()
        native.deleteLater()
        menu.deleteLater()
        qt_app.processEvents()
        apply_theme(old_theme, old_accent)


def test_settings_save_busy_lifecycle_does_not_close_or_lose_section(qt_app):
    dialog = SettingsDialog(history_limit=100, theme="dark", accent="purple")
    applied = []
    try:
        dialog.show()
        dialog.appearance_button.click()
        dialog.accent_combo.setCurrentIndex(dialog.accent_combo.findData("teal"))
        dialog.save_requested.connect(lambda: applied.append(dialog.general_selection()))
        dialog.save_button.click()
        assert dialog.applying and not dialog.save_button.isEnabled() and not dialog.cancel_button.isEnabled()
        dialog.request_save()
        dialog.reject()
        dialog.close()
        assert dialog.isVisible()
        qt_app.processEvents()
        assert len(applied) == 1 and applied[0][-1] == "teal"
        dialog.finish_apply(saved=True)
        assert dialog.isVisible() and dialog.pages.currentIndex() == 1
        assert dialog.accent_combo.currentData() == "teal" and dialog.save_button.isEnabled()
        dialog.reject()
        assert not dialog.isVisible()
    finally:
        dialog.finish_apply(saved=False)
        dialog.close()
        dialog.deleteLater()
