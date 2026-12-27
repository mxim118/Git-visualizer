"""Real overlays retain search style; native dialogs have one plain content surface."""

from pathlib import Path
import os

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QDialogButtonBox, QFrame, QLabel, QMessageBox, QPushButton, QScrollArea, QWidget,
)

from git_visualizer.domain.models.interactive_rebase import RebasePreview, ReplayRow
from git_visualizer.domain.models.repository_location import DirectoryIdentity, RepositoryLocation
from git_visualizer.presentation.dialogs.interactive_rebase_dialog import InteractiveRebaseDialog
from git_visualizer.domain.models import GitOperationKind, GitOperationState, ChangedFile
from git_visualizer.domain.enums import ConflictType
from git_visualizer.presentation.dialogs.git_operation_dialog import GitOperationDialog
from git_visualizer.presentation.dialogs.identity_dialog import IdentityDialog
from git_visualizer.presentation.dialogs.remote_settings_dialog import RemoteSettingsDialog
from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog
from git_visualizer.presentation.widgets.comparison_overlay import ComparisonOverlay
from git_visualizer.presentation.widgets.diff_overlay import DiffOverlay
from git_visualizer.presentation.widgets.file_history_overlay import FileHistoryOverlay
from git_visualizer.presentation.widgets.search_overlay import SearchOverlay
from git_visualizer.presentation.widgets.window_style import (
    CARD_MARGINS, CARD_SPACING, TITLE_STYLE, WindowMetadata,
)
from tests.unit.large_window_samples import NATIVE_NAMES, make_native_sample


@pytest.fixture(scope="module", autouse=True)
def use_real_windows_font(qt_app):
    """Offscreen Windows can otherwise render Cyrillic as placeholder squares."""
    original = qt_app.font()
    root = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    font_ids = []
    for name in ("segoeui.ttf", "segoeuib.ttf", "segoeuisl.ttf"):
        path = root / name
        if path.is_file():
            index = QFontDatabase.addApplicationFont(str(path))
            if index >= 0:
                font_ids.append(index)
    if font_ids:
        qt_app.setFont(QFont("Segoe UI", 9))
        assert QFontMetrics(qt_app.font()).inFontUcs4(0x416)
    try:
        yield
    finally:
        qt_app.setFont(original)
        for index in reversed(font_ids):
            QFontDatabase.removeApplicationFont(index)


def settings(parent):
    return SettingsDialog(
        history_limit=100,
        auto_fetch_remotes=("origin", "long-remote-" + "данные-data-" * 35),
        auto_fetch_status="Длинное состояние авто-Fetch. " * 8,
        parent=parent,
    )


@pytest.mark.parametrize("name", (*NATIVE_NAMES,"operation-bisect"))
def test_large_native_window_has_one_native_surface_and_close(qt_app, tmp_path, name):
    parent = QWidget()
    parent.resize(640, 450)
    parent.show()
    dialog = make_native_sample(name, parent, tmp_path)
    try:
        # Native title bar remains; do not simulate a workspace overlay inside
        # a decorated QDialog. Force fitting at all tested logical DPI scales.
        dialog.move(dialog.screen().availableGeometry().right() - 3, 5)
        dialog.show()
        qt_app.processEvents()
        assert dialog.screen().availableGeometry().contains(dialog.frameGeometry()), name
        assert dialog.isWindow() and dialog.windowTitle()
        assert dialog.findChild(QFrame, "large_window_card") is None
        assert dialog.findChild(QLabel, "large_window_title") is None
        assert not any(dialog.findChild(QLabel, object_name) for object_name in
                       ("identity_title", "remote_settings_title"))
        assert dialog.styleSheet() == ""
        assert dialog.layout().getContentsMargins() == CARD_MARGINS
        assert dialog.layout().spacing() == CARD_SPACING
        assert not any(b.text().strip() in ("Закрыть", "Close", "✕", "×")
                       for b in dialog.findChildren(QPushButton))
        assert bool(dialog.windowFlags() & Qt.WindowType.WindowCloseButtonHint)
        scroll = dialog.findChild(QScrollArea, "large_window_scroll")
        for button in dialog.findChildren(QPushButton):
            if not button.isVisible():
                continue
            if scroll is not None and scroll.isAncestorOf(button):
                scroll.ensureWidgetVisible(button)
                qt_app.processEvents()
                assert scroll.viewport().rect().contains(
                    button.mapTo(scroll.viewport(), button.rect().center())), (name,button.text())
            else:
                assert dialog.rect().contains(
                    button.mapTo(dialog,button.rect().bottomRight())), (name,button.text())
        if isinstance(dialog, SettingsDialog):
            box = dialog.findChild(QDialogButtonBox)
            assert dialog.isModal()
            assert box.button(QDialogButtonBox.StandardButton.Save).isVisible()
            assert box.button(QDialogButtonBox.StandardButton.Cancel).isVisible()
            assert dialog.rect().contains(box.mapTo(dialog,box.rect().bottomRight()))
        elif name == "conflict-editor":
            assert dialog.windowModality() == Qt.WindowModality.WindowModal
        else:
            assert not dialog.isModal()
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert not dialog.isVisible()
    finally:
        dialog.close()
        parent.close()


@pytest.mark.parametrize("kind", [IdentityDialog, settings])
def test_large_forms_scroll_without_hiding_actions(qt_app, kind):
    dialog = kind(None)
    try:
        dialog.resize(540, 300)
        dialog.show()
        qt_app.processEvents()
        area = dialog.findChild(QScrollArea, "large_window_scroll")
        assert area is not None
        assert area.verticalScrollBar().maximum() > 0
        if isinstance(dialog, IdentityDialog):
            area.ensureWidgetVisible(dialog.global_save_button)
            qt_app.processEvents()
            point = dialog.global_save_button.mapTo(area.viewport(), dialog.global_save_button.rect().center())
            assert area.viewport().rect().contains(point)
        else:
            box = dialog.findChild(QDialogButtonBox)
            point = box.mapTo(dialog, box.rect().center())
            assert dialog.rect().contains(point)
            assert not area.isAncestorOf(box)
    finally:
        dialog.close()


@pytest.mark.parametrize("kind", [SearchOverlay, ComparisonOverlay, FileHistoryOverlay])
def test_large_overlays_share_search_style_and_one_exit_on_small_workspace(qt_app, kind):
    root = QWidget()
    root.resize(720, 460)
    root.show()
    overlay = kind(root)
    try:
        if isinstance(overlay, SearchOverlay):
            overlay.filters_button.setChecked(True)
        overlay.show()
        qt_app.processEvents()
        card = getattr(overlay, "card", overlay)
        assert card.layout().getContentsMargins()==CARD_MARGINS
        assert card.layout().spacing()==CARD_SPACING
        assert "border-radius: 8px" in card.styleSheet()
        if card is not overlay:
            assert overlay.rect().contains(card.geometry())
        assert overlay.close_button.isVisible()
        point = overlay.close_button.mapTo(overlay, overlay.close_button.rect().center())
        assert overlay.rect().contains(point)
        close_buttons=[b for b in overlay.findChildren(QPushButton)
                       if b.text() in ("Закрыть", "Закрыть сравнение", "✕")]
        assert close_buttons == [overlay.close_button]
        closed=[]
        overlay.close_requested.connect(lambda: closed.append(True))
        overlay.close_button.click()
        assert closed==[True] and not overlay.isVisible()
    finally:
        root.close()


def test_embedded_diff_keeps_compact_panel_and_one_accessible_exit(qt_app):
    root = QWidget()
    root.resize(720,460)
    root.show()
    overlay = DiffOverlay(root)
    overlay.resize(700,440)
    try:
        overlay.show()
        qt_app.processEvents()
        assert overlay.layout().getContentsMargins() == (12,10,12,12)
        assert overlay.layout().spacing() == 6
        assert "border-radius" not in overlay.styleSheet()
        assert overlay.close_button.text() == "×"
        assert overlay.close_button.accessibleName() == "Закрыть diff"
        assert overlay.close_button.isVisible()
        assert overlay.rect().contains(overlay.close_button.mapTo(overlay,overlay.close_button.rect().bottomRight()))
        closed=[]
        overlay.close_requested.connect(lambda: closed.append(True))
        overlay.close_button.click()
        assert closed==[True] and not overlay.isVisible()
    finally:
        root.close()


def test_small_message_box_does_not_inherit_the_large_card(qt_app):
    parent = IdentityDialog()
    box = QMessageBox(QMessageBox.Icon.Warning, "Проверка", "Предупреждение", parent=parent)
    try:
        assert box.property("largeWindow") is None
        assert box.findChild(QFrame, "large_window_card") is None
        assert box.styleSheet() == ""
    finally:
        box.close()
        parent.close()


@pytest.mark.parametrize("kind", [IdentityDialog, RemoteSettingsDialog])
def test_busy_native_close_and_escape_are_blocked_but_owner_retirement_is_safe(qt_app, kind):
    dialog = kind()
    closed=[]
    dialog.finished.connect(closed.append)
    try:
        dialog.show()
        qt_app.processEvents()
        dialog.set_busy(True)
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert dialog.isVisible() and not closed
        assert dialog.findChild(QFrame, "action_feedback").isVisible()
        assert not dialog.close()
        assert dialog.isVisible()
        dialog.close_for_owner()
        assert not dialog.isVisible() and closed == [0]
    finally:
        dialog.set_busy(False)
        dialog.close()


def test_full_operation_controls_fit_on_scaled_screen(qt_app):
    parent=QWidget()
    dialog=GitOperationDialog(parent)
    path="очень-длинный-файл-" * 12 + ".txt"
    dialog.set_snapshot(
        GitOperationState(kind=GitOperationKind.CHERRY_PICK, conflicted_paths=(path,),
                          can_abort=True, can_skip=True),
        (ChangedFile(path=path, is_conflicted=True, conflict_type=ConflictType.BOTH_MODIFIED),),
    )
    try:
        dialog.show()
        qt_app.processEvents()
        assert dialog.screen().availableGeometry().contains(dialog.frameGeometry())
        for button in (dialog.mark_resolved_button, dialog.refresh_button,
                       dialog.continue_operation_button, dialog.skip_operation_button,
                       dialog.abort_operation_button):
            assert button.isVisible()
            assert button.width() >= button.minimumSizeHint().width()
            assert dialog.rect().contains(button.mapTo(dialog, button.rect().bottomRight()))
    finally:
        dialog.close()
        parent.close()


def test_long_metadata_wraps_without_changing_selectable_content(qt_app):
    text="a"*64+"\n"+"путь-текст-"*40
    metadata=WindowMetadata(text)
    try:
        metadata.resize(280, 50)
        metadata.show()
        qt_app.processEvents()
        assert metadata.minimumSizeHint().width()<280
        assert metadata.toPlainText()==text
        assert metadata.document().toPlainText()==text
        assert metadata.horizontalScrollBar().maximum()==0
        assert metadata.verticalScrollBar().maximum()>0
        metadata.selectAll()
        assert metadata.textCursor().selectedText().replace(chr(0x2029),"\n")==text
    finally:
        metadata.close()



def test_interactive_rebase_native_position_and_plan_reorder_on_scaled_screen(qt_app, tmp_path):
    """Screen fitting must use QWidget.move, never mutate the reviewed plan."""
    class ReviewController(QObject):
        branch_review_ready = Signal(object, object, object)
        branch_review_finished = Signal(object, object, object)

        def close_branch_review(self, _view):
            pass

    identity = DirectoryIdentity(path=tmp_path, device=1, file_id=1)
    location = RepositoryLocation(worktree=identity, git_dir=identity, common_dir=identity)
    oids = ("1"*40, "2"*40, "3"*40)
    preview = RebasePreview(location=location, branch="refs/heads/main", base="a"*40,
                            head=oids[-1], rows=tuple(ReplayRow(oid=oid, subject=oid[:8])
                                                     for oid in oids),
                            published=False, fingerprint="fixture")
    controller = ReviewController()
    dialog = InteractiveRebaseDialog(controller, 1, None)
    try:
        dialog.ready(1, preview, None)
        area = dialog.screen().availableGeometry()
        # Force the actual Show event's shared screen-fit timer; the old
        # InteractiveRebaseDialog.move(offset) shadowed QWidget.move(x, y).
        QWidget.move(dialog, area.right()-3, area.bottom()-3)
        dialog.show()
        qt_app.processEvents()
        assert area.contains(dialog.frameGeometry())
        assert tuple(s.oid for s in dialog.steps) == oids
        dialog.move(area.left()+5, area.top()+5)
        assert tuple(s.oid for s in dialog.steps) == oids

        # On a small logical screen all form controls remain reachable;
        # the footer remains outside the scrollable form.
        scroll = dialog.findChild(QScrollArea, "large_window_scroll")
        assert scroll is not None
        for button in (dialog.up, dialog.down, dialog.toggle, dialog.squash,
                       dialog.fixup, dialog.reset, dialog.edit_message):
            scroll.ensureWidgetVisible(button)
            qt_app.processEvents()
            point = button.mapTo(scroll.viewport(), button.rect().center())
            assert scroll.viewport().rect().contains(point)
        for button in (dialog.apply, dialog.retry, dialog.cancel):
            assert not scroll.isAncestorOf(button)
            assert dialog.rect().contains(button.mapTo(dialog,button.rect().bottomRight()))

        dialog.table.selectRow(1)
        dialog.up.click()
        assert tuple(s.oid for s in dialog.steps) == (oids[1],oids[0],oids[2])
        assert dialog.plan() is not None and dialog.apply.isEnabled()
        dialog.down.click()
        assert tuple(s.oid for s in dialog.steps) == oids
        assert dialog.table.currentRow() == 1
        assert dialog.plan() is None and not dialog.apply.isEnabled()
    finally:
        dialog.close()
