"""Production window, real isolated Git operations, two palettes and two window sizes."""
from pathlib import Path
import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QDialog
from git_visualizer.main import build_main_window
from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog
from git_visualizer.presentation.theme import colors


def wait(app, predicate, timeout=40):
    until = time.monotonic()+timeout
    while time.monotonic()<until:
        app.processEvents()
        if predicate():
            return
        QTest.qWait(20)
    assert predicate(), "timed out waiting for the real UI"


def choose_theme(pane,name,qt_app,*,accent=None):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    errors = []
    def accept():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog,SettingsDialog)
        dialog.appearance_button.click()
        dialog.theme_combo.setCurrentIndex(dialog.theme_combo.findData(name))
        if accent is not None:
            dialog.accent_combo.setCurrentIndex(dialog.accent_combo.findData(accent))
        dialog.save_button.click()
        deadline = time.monotonic() + 60
        def close_after_save():
            if dialog.applying and time.monotonic() >= deadline:
                errors.append("Settings Save did not finish")
                QDialog.done(dialog, QDialog.DialogCode.Rejected)
            elif dialog.applying:
                QTimer.singleShot(20, close_after_save)
            else:
                if not dialog.isVisible() or dialog.pages.currentIndex() != 1:
                    errors.append("Save closed Settings or reset its selected section")
                # Cancel after successful Save discards only later, unsaved edits.
                dialog.accent_combo.setCurrentIndex(dialog.accent_combo.findData("orange"))
                dialog.reject()
        QTimer.singleShot(20, close_after_save)
    QTimer.singleShot(20,accept)
    pane._open_settings_dialog()
    qt_app.processEvents()
    assert not errors, errors


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_start_and_existing_dialog_surfaces(qt_app, tmp_path, theme):
    from PySide6.QtGui import QPalette
    from git_visualizer.presentation.theme import apply_theme
    from git_visualizer.presentation.widgets.start_screen import StartScreen
    from git_visualizer.presentation.dialogs.clone_repository_dialog import CloneRepositoryDialog
    from tests.unit.large_window_samples import make_native_sample
    apply_theme(theme)
    start = StartScreen()
    try:
        for width in (740,1160):
            start.resize(width,650)
            start.show()
            start.set_recent_repositories(())
            qt_app.processEvents()
            assert all(button.isVisible() for button in (start.open_button,start.clone_button,start.create_button))
            start.set_recent_repositories(["C:/Projects/Atlas"])
            qt_app.processEvents()
            assert start.last_project.isVisible() and start.last_project.toolTip()=="C:/Projects/Atlas"
            assert not start.grab().isNull()
        for name in ("clone","remote","interactive"):
            dialog = (CloneRepositoryDialog(start) if name=="clone"
                      else make_native_sample(name,start,tmp_path))
            dialog.resize(640,475)
            dialog.show()
            qt_app.processEvents()
            assert dialog.isVisible() and not dialog.grab().isNull()
            assert dialog.palette().color(QPalette.ColorRole.WindowText).name()==colors()["text"]
            dialog.close()
    finally:
        start.close()


@pytest.mark.parametrize(("theme", "language"), [("light", "ru"), ("dark", "ru"), ("dark", "en")])
def test_real_history_and_worktree_routes(qt_app, app_settings, make_repo, git, tmp_path, monkeypatch, theme, language):
    from PySide6.QtGui import QFont, QFontDatabase
    import os
    font = Path(os.environ.get("WINDIR","C:/Windows")) / "Fonts" / "segoeui.ttf"
    if qt_app.platformName()=="offscreen" and font.exists():
        token = QFontDatabase.addApplicationFont(str(font))
        if token >= 0:
            qt_app.setFont(QFont(QFontDatabase.applicationFontFamilies(token)[0],10))
    from git_visualizer.localization import tr
    from git_visualizer.presentation.language import install_language
    previous_language = qt_app.property("gitVisualLanguage") or "ru"
    author = "Atlas Test Живой-Автор" if language == "en" else "Atlas Test"
    subject = "Searchable base Содержание-RAW" if language == "en" else "Searchable base"
    raw_line = "строка-RAW {0}" if language == "en" else "line 0"
    cache_branch = "feature/cache-ветка" if language == "en" else "feature/cache"
    repo = make_repo("atlas", commits=1)
    git(repo,"config","user.name",author)
    git(repo,"config","user.email","atlas@example.invalid")
    git(repo,"config","commit.gpgsign","false")
    (repo/"lines.txt").write_text(raw_line+"\n"+"".join(f"line {i}\n" for i in range(1,45)),encoding="utf-8")
    git(repo,"add","lines.txt");git(repo,"commit","-qm",subject)
    main = git(repo,"rev-parse","--abbrev-ref","HEAD").strip()
    start = git(repo,"rev-parse","HEAD").strip()
    for name in ("feature/search",cache_branch,"release/next"):
        git(repo,"checkout","-qb",name,start)
        file=repo/(name.split("/")[-1]+".txt")
        file.write_text(name,encoding="utf-8")
        git(repo,"add","--",file.name);git(repo,"commit","-qm",name)
    git(repo,"checkout","-q",main)
    git(repo,"merge","--no-ff","feature/search",cache_branch,"release/next","-m","Merge three lanes")
    old_head=git(repo,"rev-parse","HEAD").strip()
    app_settings.set_auto_refresh_enabled(False)
    app_settings.set_theme(theme)
    app_settings.set_accent("purple")
    app_settings.set_language(language)
    win=build_main_window(app_settings)
    win.resize(1160,740)
    win.show()
    try:
        monkeypatch.setattr(QFileDialog,"getExistingDirectory",lambda *a,**kw:str(repo))
        wait(qt_app,lambda:win.start_screen.open_button.isEnabled())
        win.start_screen.open_button.click()
        wait(qt_app,lambda:win.tab_count==1 and win.workspace_page.workspace_data and not win.controller.active_task_names())
        pane,page=win.active_pane,win.workspace_page
        graph=page.graph_view
        assert graph.edge_count==len(page.workspace_data.layout.edges)
        assert len({n.lane for n in page.workspace_data.layout.nodes}) >= 3
        assert graph.mini_map.isVisible()
        assert page.history_button.text() == tr("История")
        assert any(commit.subject == subject and commit.author_name == author for commit in page.workspace_data.commits)
        assert cache_branch in {branch.name for branch in page.workspace_data.branches}
        def shot(name):
            qt_app.processEvents()
            out=tmp_path/f"{theme}-{name}.png"
            assert win.grab().save(str(out))
            print("UX_IMAGE",out)
        shot("history")
        for width in (740,1160):
            win.resize(width,720); qt_app.processEvents()
            assert win.width()<=width+12, (width,win.width())
            before=graph.view_state()
            page.branch_button.click()
            assert page.branches_panel.isVisible() and graph.view_state()==before
            wait(qt_app,lambda:page._branch_slide >= .999)
            page.branches_panel.filter_edit.setText("cache")
            assert any(not item.isHidden() and 'cache' in item.text(0)
                       for item in page.branches_panel._branch_items())
            if language == "en":
                import re
                tree = page.branches_panel.tree
                labels = [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())]
                labels.extend(tree.topLevelItem(i).child(j).text(0)
                              for i in range(tree.topLevelItemCount())
                              for j in range(tree.topLevelItem(i).childCount()))
                assert not [label for label in labels if re.search(r"[А-Яа-яЁё]", label)
                            and cache_branch not in label]
            page.branches_panel.filter_edit.clear()
            shot("branches-"+str(width))
            page.branch_button.click()
            wait(qt_app,lambda:page.branches_panel.isHidden())
        page.details_panel.search_button.click()
        search=pane.search_overlay
        assert search.isVisible()
        search.query_edit.setText("Searchable base")
        search.search_button.click()
        wait(qt_app,lambda:search.result_count==1)
        search.results_tree.setCurrentItem(search.results_tree.topLevelItem(0))
        search.show_on_graph_button.click()
        wait(qt_app,lambda:page.selected_commit_hash==start and page.details_panel.diff_button.isEnabled())
        initial=graph.view_state()
        shot("commit")
        assert subject in page.details_panel.subject.toolTip()
        assert author in page.details_panel.summary.text()
        assert page.details_panel.details_button.text() == tr("Детали коммита")
        page.details_panel.details_button.click()
        assert page.details_panel.files_tree.isVisible()
        page.details_panel.diff_button.click()
        wait(qt_app,lambda:pane.diff_overlay.isVisible() and pane.diff_overlay.diff_view.editor.toPlainText())
        assert raw_line in pane.diff_overlay.diff_view.editor.toPlainText()
        pane.diff_overlay.close_button.click()
        assert page.selected_commit_hash==start and graph.view_state()==initial
        next_theme="dark" if theme=="light" else "light"
        choose_theme(pane,next_theme,qt_app,accent="teal")
        assert app_settings.theme()==next_theme and app_settings.accent()=="teal"
        assert graph.view_state()==initial and page.selected_commit_hash==start
        assert colors()["accent"] == ("#64d5d4" if next_theme=="dark" else "#0a6063")
        choose_theme(pane,theme,qt_app,accent="purple")
        assert app_settings.accent()=="purple"
        assert graph.view_state()==initial

        text=(repo/"lines.txt").read_text(encoding="utf-8")
        (repo/"lines.txt").write_text(text.replace("line 2\n","changed first\n").replace("line 36\n","changed second\n"),encoding="utf-8")
        page.changes_button.click()
        pane.workspace_page.changes_panel.refresh_button.click()
        panel=page.changes_panel
        wait(qt_app,lambda:panel.unstaged_files and not pane.controller.active_task_names())
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        wait(qt_app,lambda:pane.hunk_panel.hunk_count==2 and pane.diff_overlay.isVisible() and pane.diff_overlay.inline_hunks.buttons)
        assert pane.diff_overlay.parentWidget() is panel.preview
        message = "Stage just the first hunk Сохранить-RAW" if language == "en" else "Stage just the first hunk"
        panel.message_edit.setPlainText(message)
        page.history_button.click()
        assert graph.view_state()==initial
        page.changes_button.click()
        assert panel.message_edit.toPlainText()==message and panel.selected_file.path=="lines.txt"
        shot("changes")
        first=pane.diff_overlay.inline_hunks.buttons[0]
        assert first.isVisible() and first.property("hunkIndex")==0
        first.click()
        wait(qt_app,lambda:panel.staged_files and not pane.controller.active_task_names())
        staged=git(repo,"diff","--cached","--","lines.txt")
        assert "changed first" in staged and "changed second" not in staged
        assert "changed second" in git(repo,"diff","--","lines.txt")
        panel.commit_button.click()
        wait(qt_app,lambda:not panel.message_edit.toPlainText() and not pane.controller.active_task_names())
        assert git(repo,"log","-1","--format=%s").strip()==message
        assert old_head==git(repo,"rev-parse","HEAD^").strip()
        assert git(repo,"diff","--cached").strip()==""
        assert "changed second" in git(repo,"diff","--","lines.txt")
    finally:
        if win.active_pane:
            win.workspace_page.changes_panel.message_edit.clear()
        win.close()
        install_language(qt_app, previous_language)
