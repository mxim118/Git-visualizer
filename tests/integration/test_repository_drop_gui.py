"""FR-REPO-15 Qt external MIME delivery through real shell widgets."""
import threading
from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QApplication

from .test_repository_tabs import window, ui_open
from .test_gui_main_flow import wait_until


def drop_mime(*urls):
    mime = QMimeData()
    mime.setUrls([x if isinstance(x, QUrl) else QUrl.fromLocalFile(str(x)) for x in urls])
    return mime


def deliver(target, mime, *, point=None, actions=Qt.DropAction.CopyAction | Qt.DropAction.MoveAction):
    pos = point if point is not None else target.rect().center()
    button = Qt.MouseButton.LeftButton
    mods = Qt.KeyboardModifier.NoModifier
    enter = QDragEnterEvent(pos, actions, mime, button, mods)
    QApplication.sendEvent(target, enter)
    if not enter.isAccepted():
        return False
    move = QDragMoveEvent(pos, actions, mime, button, mods)
    QApplication.sendEvent(target, move)
    assert move.isAccepted()
    event = QDropEvent(QPointF(pos), actions, mime, button, mods)
    QApplication.sendEvent(target, event)
    assert event.isAccepted() and event.dropAction() == Qt.DropAction.CopyAction
    return True


def await_drop(win, qt_app, count):
    wait_until(qt_app, lambda: not win.drop_in_progress and win.tab_count == count, timeout=60)


def test_drop_mixed_start_screen_orders_real_probes_reuses_tabs_and_reports_reasons(
    window, qt_app, monkeypatch, make_repo, git, tmp_path,
):
    win, errors = window
    a = make_repo("Рабочая копия А")
    nested = a / "nested folder"
    nested.mkdir()
    b = make_repo("second")
    plain = tmp_path / "not-git"
    plain.mkdir()
    bare = tmp_path / "bare.git"
    bare.mkdir()
    git(bare, "init", "--bare", "-q")
    file = a / "file0.txt"
    before = [(p / ".git/index").read_bytes() for p in (a, b)]
    configs = [(p / ".git/config").read_bytes() for p in (a, b)]
    orig = win._probe._repository_service.open_context
    probes = []
    gui_thread = threading.get_ident()
    def observed(path):
        assert threading.get_ident() != gui_thread
        probes.append(Path(path))
        return orig(path)
    monkeypatch.setattr(win._probe._repository_service, "open_context", observed)
    assert deliver(win.active_pane.start_screen, drop_mime(
        a, file, plain, bare, QUrl("https://example.invalid/repo"),
        b, nested, QUrl("file://unreachable.invalid/share/folder"),
    ))
    await_drop(win, qt_app, 2)
    assert probes == [a, plain, bare, b, nested]
    assert [p.controller.repository.path for p in win.panes] == [a, b]
    assert win.active_pane is win.panes[0]
    assert not errors and not (plain / ".git").exists()
    msg = win.statusBar().currentMessage()
    assert "Открыто новых: 2" in msg and "уже открыто: 1" in msg and "пропущено: 5" in msg
    from git_visualizer.presentation.widgets.action_feedback import ActionFeedback
    notice = win.active_pane.findChild(ActionFeedback)
    assert notice is not None and notice.isVisible() and notice.body.text() == msg
    assert QApplication.activeModalWidget() is None
    for reason in ("не каталог", "не рабочая копия Git", "bare-репозиторий", "не локальный файловый URL", "сетевой путь"):
        assert reason in msg
    wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=60)
    assert [(p / ".git/index").read_bytes() for p in (a, b)] == before
    assert [(p / ".git/config").read_bytes() for p in (a, b)] == configs


def test_drop_tab_row_duplicate_limit_and_whole_package_refusal(
    window, qt_app, monkeypatch, make_repo,
):
    win, errors = window
    a, b, c = [make_repo(name) for name in ("A", "B", "C")]
    ui_open(win, qt_app, monkeypatch, a, 1)
    orig = win._probe._repository_service.open_context
    probes = []
    def observed(path):
        probes.append(Path(path))
        return orig(path)
    monkeypatch.setattr(win._probe._repository_service, "open_context", observed)
    assert not deliver(win.tab_bar, drop_mime(*([b] * 13)))
    assert not probes and win.tab_count == 1
    assert "превышен лимит" in win.statusBar().currentMessage()
    from git_visualizer.presentation.windows import tabbed_main_window
    assert tabbed_main_window.MAX_OPEN_TABS == 12
    # Exercise exact production limit branch without spawning twelve more history loads.
    monkeypatch.setattr(tabbed_main_window, "MAX_OPEN_TABS", 2)
    assert deliver(win.tab_bar, drop_mime(b, c, a))
    await_drop(win, qt_app, 2)
    assert probes == [b, c, a]
    assert win.active_pane is win.panes[0] and not errors
    assert "предел открытых вкладок" in win.statusBar().currentMessage()
    # Pure unsupported or failed candidates leave the prior active tab.
    assert not deliver(win.tab_bar, drop_mime(a / "file0.txt", QUrl("https://example.invalid/")))
    assert win.active_pane is win.panes[0]
    assert not deliver(win.tab_bar, drop_mime(c), actions=Qt.DropAction.MoveAction)
    assert len(probes) == 3


def test_drop_workspace_background_and_protected_graph_and_text_editor(
    window, qt_app, monkeypatch, make_repo,
):
    win, errors = window
    a, b = [make_repo(name) for name in ("A", "B")]
    ui_open(win, qt_app, monkeypatch, a, 1)
    pane = win.active_pane
    graph = pane.workspace_page.graph_view
    # Send the actual propagated enter to the workspace at a graph location.
    pos = graph.mapTo(pane.workspace_page, graph.rect().center())
    graph_mime = drop_mime(b)
    enter = QDragEnterEvent(pos, Qt.DropAction.CopyAction, graph_mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(pane.workspace_page, enter)
    assert not enter.isAccepted() and not win.drop_in_progress
    pane.workspace_page.changes_button.click()
    changes = pane.workspace_page.changes_panel
    changes.tabs.setCurrentWidget(changes.stash_panel)
    qt_app.processEvents()
    editor = changes.stash_panel.message_edit
    assert editor.isVisible()
    pos = editor.mapTo(pane.workspace_page, editor.rect().center())
    editor_mime = drop_mime(b)
    enter = QDragEnterEvent(pos, Qt.DropAction.CopyAction, editor_mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(pane.workspace_page, enter)
    assert not enter.isAccepted() and not win.drop_in_progress
    text = QMimeData()
    text.setText(str(b))
    assert not deliver(pane.workspace_page.top_bar, text)
    # Top bar is an accessible workspace background; a directory is accepted there.
    assert deliver(pane.workspace_page.top_bar, drop_mime(b))
    await_drop(win, qt_app, 2)
    assert win.active_pane.controller.repository.path == b and not errors


def test_serial_drop_remains_responsive_and_last_tab_can_close_mid_probe(
    window, qt_app, monkeypatch, make_repo,
):
    win, errors = window
    a, b, c = [make_repo(name) for name in ("A", "B", "C")]
    ui_open(win, qt_app, monkeypatch, a, 1)
    entered, release = threading.Event(), threading.Event()
    calls = []
    orig = win._probe._repository_service.open_context
    def delayed(path):
        calls.append(Path(path))
        if Path(path) == b:
            entered.set()
            assert release.wait(30)
        return orig(path)
    monkeypatch.setattr(win._probe._repository_service, "open_context", delayed)
    assert deliver(win.tab_bar, drop_mime(b, c))
    try:
        wait_until(qt_app, entered.is_set, timeout=10)
        assert calls == [b] and win.drop_in_progress
        assert not win.actions["open"].isEnabled()
        win.actions["journal"].trigger()
        assert win._journal_dialog.isVisible()
        win._journal_dialog.close()
        win.request_close_tab(0)
        wait_until(qt_app, lambda: win.tab_count == 0, timeout=10)
        assert win.drop_in_progress and calls == [b]
        assert not win.request_open(str(c))
    finally:
        release.set()
    await_drop(win, qt_app, 2)
    assert calls == [b, c] and win.active_pane.controller.repository.path == c
    assert not errors


def test_close_window_cancels_remaining_drop_items_and_late_probe(window, qt_app, monkeypatch, make_repo):
    win, errors = window
    a, b = [make_repo(name) for name in ("A", "B")]
    entered, release = threading.Event(), threading.Event()
    calls = []
    orig = win._probe._repository_service.open_context
    def delayed(path):
        calls.append(Path(path))
        entered.set()
        assert release.wait(30)
        return orig(path)
    monkeypatch.setattr(win._probe._repository_service, "open_context", delayed)
    assert deliver(win.active_pane.start_screen, drop_mime(a, b))
    try:
        wait_until(qt_app, entered.is_set, timeout=10)
        win.close()
        assert win._closing_requested and not win.drop_in_progress
    finally:
        release.set()
    wait_until(qt_app, lambda: not win.isVisible(), timeout=30)
    assert calls == [a] and win.tab_count == 0 and not errors


def test_directory_disappearing_after_drop_is_rechecked_before_git_and_preserves_active(
    window, qt_app, monkeypatch, make_repo, tmp_path,
):
    win, errors = window
    a = make_repo("A")
    gone = tmp_path / "disappearing"
    gone.mkdir()
    ui_open(win, qt_app, monkeypatch, a, 1)
    pane = win.active_pane
    orig = win._probe._repository_service.open_context
    probes = []
    def observed(path):
        probes.append(Path(path))
        return orig(path)
    monkeypatch.setattr(win._probe._repository_service, "open_context", observed)
    assert deliver(win.tab_bar, drop_mime(gone))
    # No worker has started: the queue is advanced via the GUI event loop.
    gone.rename(tmp_path / "moved")
    await_drop(win, qt_app, 1)
    assert win.active_pane is pane and not probes and not errors
    assert "каталог не найден или недоступен" in win.statusBar().currentMessage()
    assert not (tmp_path / "moved" / ".git").exists()


def test_drop_linked_worktree_remains_distinct_and_nested_alias_activates_existing(
    window, qt_app, make_repo, git, tmp_path,
):
    win, errors = window
    main = make_repo("primary")
    linked = tmp_path / "linked worktree"
    git(main, "worktree", "add", "-b", "side", str(linked))
    nested = linked / "nested"
    nested.mkdir()
    assert deliver(win.active_pane.start_screen, drop_mime(main, linked, nested))
    await_drop(win, qt_app, 2)
    a, b = [p.controller.location for p in win.panes]
    assert a.tab_key != b.tab_key and a.common_dir.key == b.common_dir.key
    assert win.active_pane is win.panes[1] and not errors
    assert "Открыто новых: 2; уже открыто: 1" in win.statusBar().currentMessage()
