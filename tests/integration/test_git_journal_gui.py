"""FR-GIT-04 real application scope, modeless UI and source attribution."""
import subprocess

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest

from git_visualizer.domain.models.git_journal import GitCommandContext, GitCommandSource, GitScopeId, git_command_context
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.git_errors import GitLaunchError, GitReadLimitError, GitTimeoutError
from .test_gui_main_flow import wait_until
from .test_repository_tabs import ui_open, window


def table_strings(dialog):
    return [dialog.table.model().index(r,c).data()
            for r in range(dialog.table.model().rowCount())
            for c in range(dialog.table.model().columnCount())]


def test_modeless_journal_start_current_tab_and_all_session(window,qt_app,monkeypatch,make_repo):
    win,errors=window
    wait_until(qt_app,lambda: not win.runner.active_tasks(),timeout=30)
    before=win.git_journal.snapshot()
    assert before[1] and any(x.operation.type_name=="version" and x.context.source is GitCommandSource.BACKGROUND for x in before[1])
    assert win.actions["journal"].isEnabled()
    win.actions["journal"].trigger()
    dialog=win._journal_dialog
    qt_app.processEvents()
    assert dialog.isVisible() and not dialog.isModal() and QApplication.activeModalWidget() is None
    assert dialog.filters.currentIndex()==0 and dialog.table.model().rowCount()==0 and dialog.empty_label.isVisible()
    dialog.filters.setCurrentIndex(1)
    assert dialog.table.model().rowCount()>0 and "Без репозитория" in table_strings(dialog)
    assert win.git_journal.snapshot()==before
    QTest.keyClick(dialog,Qt.Key.Key_Escape)
    assert not dialog.isVisible()
    a,b=make_repo("A/same"),make_repo("B/same")
    ui_open(win,qt_app,monkeypatch,a,1)
    first=win.active_pane.controller.task_scope.journal_tab_key
    ui_open(win,qt_app,monkeypatch,b,2)
    second=win.active_pane.controller.task_scope.journal_tab_key
    assert first and second and first!=second
    before=win.git_journal.snapshot()
    win.actions["journal"].trigger()
    dialog.filters.setCurrentIndex(0)
    assert dialog.table.model().rowCount()>0
    assert all(dialog.table.model().index(i,2).data()=="same" for i in range(dialog.table.model().rowCount()))
    assert all(dialog.table.model().index(i,3).data().startswith(f"{second[0]}:{second[1]}:") for i in range(dialog.table.model().rowCount()))
    win.tab_bar.setCurrentIndex(0)
    wait_until(qt_app,lambda: dialog.table.model().rowCount()>0 and
               dialog.table.model().index(0,3).data().startswith(f"{first[0]}:{first[1]}:"),timeout=10)
    assert all(dialog.table.model().index(i,3).data().startswith(f"{first[0]}:{first[1]}:") for i in range(dialog.table.model().rowCount()))
    dialog.filters.setCurrentIndex(1)
    ids=[dialog.table.model().index(i,3).data() for i in range(dialog.table.model().rowCount())]
    assert any(i.startswith(f"{first[0]}:{first[1]}:") for i in ids)
    assert any(i.startswith(f"{second[0]}:{second[1]}:") for i in ids)
    assert win.git_journal.snapshot()==before and not errors
    QTest.keyClick(dialog,Qt.Key.Key_Escape)


def test_paging_ring_limit_outcomes_clear_and_no_secrets_in_ui(window,qt_app,monkeypatch):
    win,errors=window
    wait_until(qt_app,lambda: not win.runner.active_tasks(),timeout=30)
    win.git_journal.clear()
    secret="UI_JOURNAL_SECRET_7781"
    monkeypatch.setenv("SYNTHETIC_GIT_SECRET",secret)
    raw=(secret+"-bytes").encode()+b"\x00\xff"
    def proc(command,**kwargs):
        return subprocess.CompletedProcess(command,0,stdout=raw,stderr=raw)
    runner=GitRunner(process_runner=proc,journal=win.git_journal)
    def failing(error):
        def run(*args,**kwargs):
            raise error
        return GitRunner(process_runner=run,journal=win.git_journal)
    with git_command_context(GitCommandContext(GitCommandSource.MANUAL,GitScopeId(99,1,1),"Display Repo")):
        for i in range(504):
            runner.run(["status","--untracked-files="+secret])
        with pytest.raises(GitTimeoutError):
            failing(subprocess.TimeoutExpired(secret,.5,output=raw,stderr=raw)).run(["fetch","https://u:"+secret+"@example.invalid/a"])
        with pytest.raises(GitLaunchError):
            failing(OSError(secret)).run(["-c","http.extraHeader=Authorization: "+secret,"push"])
        with pytest.raises(GitReadLimitError):
            runner.run_bytes(["diff","--",secret],max_bytes=2,stdin_data=raw)
        # Nonzero check=False is shown by exit code, not by raw stderr.
        GitRunner(process_runner=lambda command,**kwargs: subprocess.CompletedProcess(command,72,stdout=raw,stderr=raw),
                  journal=win.git_journal).run(["log","--grep="+secret],check=False)
    before=win.git_journal.snapshot()
    assert len(before[1])==500 and secret not in repr(before)
    win.actions["journal"].trigger()
    dialog=win._journal_dialog
    dialog.filters.setCurrentIndex(1)
    assert dialog.table.model().rowCount()==100 and dialog.more_button.isVisible()
    assert [dialog.table.model().index(i,6).data() for i in range(4)]==["72","Лимит вывода","Не запущена","Таймаут"]
    assert dialog.table.model().index(0,3).data()=="99:1:1"
    assert dialog.table.model().index(0,4).data()=="Ручной"
    assert dialog.table.model().index(0,1).data().isdigit()
    for expected in (200,300,400,500):
        dialog.more_button.click()
        assert dialog.table.model().rowCount()==expected
    assert not dialog.more_button.isVisible()
    values="\n".join(table_strings(dialog))
    assert secret not in values and "example.invalid" not in values and "http.extraHeader" not in values
    assert all(secret not in (dialog.table.model().index(r,c).data(Qt.ItemDataRole.ToolTipRole) or "")
               for r in range(dialog.table.model().rowCount()) for c in range(dialog.table.model().columnCount()))
    assert win.git_journal.snapshot()==before
    dialog.clear_button.click()
    assert not win.git_journal.snapshot()[1] and dialog.table.model().rowCount()==0 and dialog.empty_label.isVisible()
    QTest.keyClick(dialog,Qt.Key.Key_Escape)
    win.actions["journal"].trigger()
    assert dialog.table.model().rowCount()==0 and not errors
    QTest.keyClick(dialog,Qt.Key.Key_Escape)


def test_identical_status_source_is_task_context_not_argv(window,qt_app,monkeypatch,make_repo):
    win,errors=window
    root=make_repo("journal-source")
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    key=pane.controller.task_scope.journal_tab_key
    coord=win.refresh_coordinator
    applied=[]
    pane.controller.local_refresh_applied.connect(applied.append)
    # Separate the explicit/manual sample from independent watcher/focus/poll
    # requests so an earlier automatic completion cannot satisfy the wait.
    coord.host.removeEventFilter(coord)
    coord.watcher.blockSignals(True)
    coord.set_enabled(True)
    coord.set_active_visible(True)
    coord.poll.stop()
    try:
        wait_until(qt_app,lambda: bool(applied) and not win.runner.active_tasks(),timeout=45)
        def statuses(source):
            return [r for r in win.git_journal.snapshot()[1] if r.operation.type_name=="status"
                    and r.context.scope is not None and r.context.scope.tab_key==key and r.context.source is source]
        background=statuses(GitCommandSource.BACKGROUND)
        assert background and all(r.context.repository_name=="journal-source" for r in background)
        (root/"file0.txt").write_text("outside")
        prior=len(applied)
        win.actions['refresh'].trigger()
        assert coord.queue.pending and coord.queue.source is GitCommandSource.MANUAL
        wait_until(qt_app,lambda: len(applied)>prior and not win.runner.active_tasks(),timeout=45)
        manual=statuses(GitCommandSource.MANUAL)
        assert manual and manual[0].context.scope.request!=background[0].context.scope.request
        assert manual[0].operation.display==background[0].operation.display
        coord.set_enabled(False)
        win.actions["journal"].trigger()
        dialog=win._journal_dialog
        assert "Фоновый" in table_strings(dialog) and "Ручной" in table_strings(dialog)
        assert not errors
        QTest.keyClick(dialog,Qt.Key.Key_Escape)
    finally:
        coord.set_enabled(False)
