"""Regression routes from the visual/manual review; no global QSettings or live remotes."""
from datetime import datetime, timezone
from threading import Thread

from PySide6.QtCore import QPersistentModelIndex, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton

from git_visualizer.domain.models.git_journal import (
    GitCommandContext, GitCommandOutcome, GitCommandSource, GitJournalEntry, GitScopeId, SafeGitOperation,
)
from git_visualizer.domain.models.favorite_repository import FavoriteRepository
from git_visualizer.presentation.widgets.action_feedback import ActionFeedback
from .test_gui_main_flow import wait_until
from .test_repository_tabs import window, ui_open


def feedback(pane):
    notice = pane.findChild(ActionFeedback, "action_feedback")
    assert notice is not None and notice.isVisible()
    return notice


def test_one_visible_name_long_paths_same_names_and_hover(window, qt_app, monkeypatch, make_repo):
    win, errors = window
    name = "Длинное-имя-" * 6
    a, b = (make_repo(parent + "/" + name) for parent in ("первый", "второй"))
    screen = win.start_screen
    screen.set_recent_repositories((str(a),))
    favorites = [FavoriteRepository.from_location(win._probe._repository_service.open_context(root).location) for root in (a,b)]
    screen.set_favorite_repositories(favorites[:1])
    qt_app.processEvents()
    for listing in (screen.favorite_list, screen.recent_list):
        item = listing.item(0)
        assert item.text() == name and not item.toolTip()
        value = item.data(Qt.ItemDataRole.UserRole)
        assert (value.path if isinstance(value, FavoriteRepository) else value) == str(a)
        assert not listing.horizontalScrollBar().isVisible()
        assert listing.viewport().height() >= listing.visualItemRect(item).height() > 0
        assert 1 < listing.visualItemRect(item).width() <= listing.viewport().width()
        assert listing.viewport().rect().contains(listing.visualItemRect(item).center())
    screen.set_recent_repositories((str(a), str(b)))
    screen.set_favorite_repositories(favorites)
    for listing in (screen.recent_list, screen.favorite_list):
        assert [listing.item(i).text() for i in range(2)] == [name, name]
        item = listing.item(1)
        assert not item.toolTip()
        value = item.data(Qt.ItemDataRole.UserRole)
        assert (value.path if isinstance(value, FavoriteRepository) else value) == str(b)
    screen.recent_list.setCurrentRow(1)
    QTest.keyClick(screen.recent_list, Qt.Key.Key_Return)
    wait_until(qt_app,lambda: win.tab_count == 1 and win.controller.workspace is not None,timeout=45)
    assert win.controller.repository.path == b and not errors


def test_real_thirteenth_tab_refusal_close_shortcut_and_stale_ref(window, qt_app, monkeypatch, make_repo):
    win, errors = window
    roots = [make_repo("repo-" + str(n), commits=0) for n in range(13)]
    for n, root in enumerate(roots[:12],1):
        ui_open(win,qt_app,monkeypatch,root,n)
    last = win.active_pane
    ui_open(win,qt_app,monkeypatch,roots[-1],12)
    notice = feedback(last)
    assert "12" in notice.body.text() and "Закройте" in notice.body.text()
    assert win.active_pane is last and QApplication.activeModalWidget() is None
    # Secondary status messages can disappear without hiding the explanation.
    last.statusBar().clearMessage()
    assert notice.isVisible()
    ui_open(win,qt_app,monkeypatch,roots[0],12)
    pane = win.active_pane
    with monkeypatch.context() as patch:
        patch.setattr(type(pane.controller),"write_in_progress",property(lambda ctrl: ctrl is pane.controller))
        close = next(win.tab_bar.tabButton(0, side) for side in (win.tab_bar.ButtonPosition.LeftSide,
                     win.tab_bar.ButtonPosition.RightSide) if win.tab_bar.tabButton(0, side) is not None)
        QTest.mouseClick(close,Qt.MouseButton.LeftButton)
        toast=feedback(pane)
        assert "запись" in toast.body.text() and "repo-0" in toast.body.text() and win.tab_count==12
        toast.findChild(QToolButton).click()
        assert toast.isHidden()
        QTest.keyClick(win.tab_bar,Qt.Key.Key_W,Qt.KeyboardModifier.ControlModifier)
        assert feedback(pane) is toast and "запись" in toast.body.text()
        top_bar = pane.workspace_page.top_bar
        top_bar.close_button.setEnabled(False)
        toast.findChild(QToolButton).click()
        options = top_bar.options_button
        repo_menu = options.menu()
        repo_menu.popup(options.mapToGlobal(options.rect().bottomLeft()))
        qt_app.processEvents()
        close_action = next(a for a in repo_menu.actions() if a.text()==top_bar.close_button.text())
        assert not close_action.isEnabled()
        QTest.mouseClick(repo_menu, Qt.MouseButton.LeftButton, pos=repo_menu.actionGeometry(close_action).center())
        assert toast.isHidden() and win.tab_count == 12
        repo_menu.close()
        menu = win.action_registry.menu
        menu.popup(win.tab_bar.mapToGlobal(win.tab_bar.rect().center()))
        qt_app.processEvents()
        assert not win.actions["close"].isEnabled()
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(win.actions["close"]).center())
        assert feedback(pane) is toast and not menu.isVisible() and win.tab_count == 12
        assert not win.close() and "перед выходом" in toast.body.text()
    pane._on_branch_switch_requested("исчезнувшая")
    assert "Ветка не найдена" in toast.body.text() and QApplication.activeModalWidget() is None
    toast.findChild(QToolButton).click()
    assert not toast.isVisible() and not errors


def test_virtual_journal_updates_bursts_preserve_selection_and_remain_modeless(window, qt_app):
    win, errors = window
    wait_until(qt_app,lambda: not win.runner.active_tasks(),timeout=30)
    ring = win.git_journal
    ring.clear()
    ctx = GitCommandContext(GitCommandSource.BACKGROUND,GitScopeId(1,1,1),"fixture")
    def add(n):
        ring.append(GitJournalEntry(datetime.now(timezone.utc),n,ctx,SafeGitOperation("status","status"),
                                    GitCommandOutcome.EXIT,0,None))
    for n in range(500):
        add(n)
    win.actions["journal"].trigger()
    dialog=win._journal_dialog
    dialog.filters.setCurrentIndex(1)
    for _ in range(4):
        dialog.more_button.click()
    model=dialog.table.model()
    assert model.rowCount()==500
    selected=QPersistentModelIndex(model.index(20,1))
    dialog.table.selectionModel().setCurrentIndex(selected,dialog.table.selectionModel().SelectionFlag.SelectCurrent)
    resets=[]
    model.modelReset.connect(lambda: resets.append(1))
    # A producer thread never touches Qt and an eligible refresh does not
    # reconstruct all rows, reset selection, or enqueue one update per append.
    worker=Thread(target=lambda: [add(n) for n in range(60)])
    worker.start()
    worker.join(3)
    assert not worker.is_alive()
    beat=[]
    QTimer.singleShot(0,lambda: beat.append(1))
    wait_until(qt_app,lambda: bool(beat) and model.index(0,1).data()=="59",timeout=5)
    assert not resets and selected.isValid() and selected.row()==80 and selected.data()=="479"
    assert dialog.table.currentIndex().row()==80 and model.rowCount()==500
    assert not errors and QApplication.activeModalWidget() is None
    QTest.keyClick(dialog,Qt.Key.Key_Escape)
    assert not dialog.isVisible() and model.rowCount()==0


def test_manual_rejection_is_visible_background_refresh_and_stale_delivery_are_quiet(
        window, qt_app, monkeypatch, make_repo):
    win, errors = window
    a, b = make_repo("A"), make_repo("B")
    ui_open(win,qt_app,monkeypatch,a,1)
    pane = win.active_pane
    # A timer refusal remains in the pane state (not a popup).
    pane.controller.local_refresh_failed.emit(True)
    assert not pane.findChildren(ActionFeedback)
    pane.controller.manual_local_refresh_failed.emit(True)
    notice = feedback(pane)
    assert "локальное чтение" in notice.body.text()
    notice.findChild(QToolButton).click()
    # A user-facing async refusal belongs to the origin, never to B.
    ui_open(win,qt_app,monkeypatch,b,2)
    pane.action_problem("Проверьте исходную ветку.")
    assert not win.active_pane.findChildren(ActionFeedback)
    win.tab_bar.setCurrentIndex(0)
    wait_until(qt_app,lambda: notice.isVisible())
    assert notice.body.text()=="Проверьте исходную ветку."
    # Repeated foreground refusal reuses one dismissible popup.
    pane._on_branch_comparison_requested(("refs/heads/main","refs/heads/main"))
    assert "две разные" in notice.body.text()
    pane._on_compare_with_base_requested("dead")
    assert "точку A" in notice.body.text()
    pane._on_tag_delete_requested("removed")
    assert "Тег не найден" in notice.body.text()
    pane._on_conflict_resolution_finished("example.txt", False)
    assert notice.heading.text() == "Конфликт не разрешён" and "example.txt" in notice.body.text()
    pane._finish_search_reveal("Коммит больше не виден в доступной истории.")
    assert notice.heading.text() == "Не удалось перейти к коммиту"
    assert len(pane.findChildren(ActionFeedback))==1 and not errors
