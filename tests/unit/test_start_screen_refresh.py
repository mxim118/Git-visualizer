"""Visual launcher routes, real saved values and existing signals only."""
from pathlib import Path
import os

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtTest import QTest
from git_visualizer.application.services.git_environment_service import GitEnvironment
from git_visualizer.domain.models.favorite_repository import FavoriteRepository
from git_visualizer.domain.models.repository_location import DirectoryIdentity, RepositoryLocation
from git_visualizer.presentation.theme import apply_theme
from git_visualizer.presentation.widgets.start_screen import StartScreen


@pytest.mark.parametrize("theme", ["light","dark"])
def test_reference_launcher_states(qt_app,tmp_path,theme):
    if qt_app.platformName()=="offscreen":
        font = Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"/"segoeui.ttf"
        token = QFontDatabase.addApplicationFont(str(font))
        if token>=0:
            qt_app.setFont(QFont(QFontDatabase.applicationFontFamilies(token)[0],10))
    apply_theme(theme)
    screen = StartScreen()
    screen.resize(1120,650)
    screen.show()

    def capture(name):
        qt_app.processEvents()
        target=tmp_path/f"{theme}-{name}.png"
        assert screen.grab().save(str(target))
        card=screen._card
        img=card.grab().toImage().scaled(card.width(),card.height())
        # Compare dot to neighboring plain background at the same row.
        # The grid extends across the card, but has more contrast at the right.
        left_x=20
        right_x=8+((card.width()-24-8)//12)*12
        def contrast(x):
            a,b=img.pixelColor(x,8),img.pixelColor(x+4,8)
            return sum(
                abs(getattr(a,c)()-getattr(b,c)()) for c in ("red","green","blue"))
        assert contrast(right_x)>contrast(left_x), (name,contrast(left_x),contrast(right_x))
        print("START_CAPTURE",target)

    try:
        screen.set_recent_repositories(())
        screen.set_favorite_repositories(())
        screen.show_git_environment(GitEnvironment(version=(2,23,0),raw_version="git version 2.23.0"))
        qt_app.processEvents()
        assert screen.git_status_label.isHidden()
        assert screen.empty_open_button.isVisible() and screen.create_button.isVisible() and screen.clone_button.isVisible()
        assert not screen.last_project.isVisible() and not screen.lists.isVisible()
        capture("first-run")

        atlas=Path("C:/Projects/Atlas")
        gitdir=atlas/".git"
        loc=RepositoryLocation(worktree=DirectoryIdentity(path=atlas,device=1,file_id=10),git_dir=DirectoryIdentity(path=gitdir,device=1,file_id=11),
                               common_dir=DirectoryIdentity(path=gitdir,device=1,file_id=11))
        favorite=FavoriteRepository.from_location(loc)
        paths=("C:\\Projects\\git-visualizer",str(atlas),"C:\\Projects\\Sandbox",
               "C:\\"+"Very-long-directory\\"*12+"Repo")
        screen.set_recent_repositories(paths)
        screen.set_favorite_repositories((favorite,))
        screen.lists.setCurrentIndex(0)
        qt_app.processEvents()
        assert screen._last_location.full_text==paths[0]
        assert screen.last_project.isVisible() and screen.last_project.toolTip()==paths[0]
        assert not screen._empty_box.isVisible() and not screen.clone_button.isVisible()
        assert screen.lists.isVisible() and screen.recent_list.count()==len(paths)
        assert not screen.recent_list.item(3).toolTip()
        assert screen.recent_list.item(3).data(Qt.ItemDataRole.UserRole)==paths[3]
        capture("recents")
        screen.lists.setCurrentIndex(1)
        qt_app.processEvents()
        assert screen.favorite_list.isVisible() and not screen.favorite_list.item(0).toolTip()
        assert screen.favorite_list.item(0).data(Qt.ItemDataRole.UserRole)==favorite
        capture("favorites")

        opened=[]; removed=[]; added=[]; created=[]; settings=[]
        screen.recent_repository_requested.connect(opened.append)
        screen.favorite_remove_requested.connect(removed.append)
        screen.favorite_add_requested.connect(added.append)
        screen.create_repository_requested.connect(lambda:created.append(True))
        screen.settings_requested.connect(lambda:settings.append(True))
        screen.last_project.click()
        assert opened==[paths[0]]
        screen.more_menu.aboutToShow.emit()
        screen._more_actions[1][0].trigger()
        screen._more_actions[2][0].trigger()
        assert created==[True] and settings==[True]
        screen.lists.setCurrentIndex(0)
        qt_app.processEvents()
        row=screen.recent_list.visualItemRect(screen.recent_list.item(1))
        QTest.mouseClick(screen.recent_list.viewport(),Qt.MouseButton.LeftButton,pos=QPoint(row.right()-43,row.center().y()))
        assert removed==[favorite]
        blank=screen.recent_list.visualItemRect(screen.recent_list.item(0))
        QTest.mouseClick(screen.recent_list.viewport(),Qt.MouseButton.LeftButton,pos=QPoint(blank.right()-43,blank.center().y()))
        assert added==[paths[0]] and opened==[paths[0]]
        QTest.mouseDClick(screen.recent_list.viewport(),Qt.MouseButton.LeftButton,pos=QPoint(blank.right()-43,blank.center().y()))
        assert opened==[paths[0]]
        screen.recent_list.setCurrentRow(0)
        QTest.keyClick(screen.recent_list,Qt.Key.Key_Space)
        assert added==[paths[0],paths[0]]
        QTest.mouseClick(screen.recent_list.viewport(),Qt.MouseButton.LeftButton,pos=QPoint(row.right()-10,row.center().y()))
        assert opened[-1]==str(atlas)
        screen.set_open_enabled(False)
        screen.more_menu.aboutToShow.emit()
        assert not screen._more_actions[0][0].isEnabled() and not screen._more_actions[1][0].isEnabled()
        assert screen._more_actions[2][0].isEnabled()
        screen.set_open_enabled(True)
        screen.resize(720,520)
        qt_app.processEvents()
        assert screen.width()<=732 and screen.more_button.isVisible()
        assert screen._card.geometry().right()<=screen._content.width()
        capture("narrow")
        screen.set_recent_repositories(())
        assert screen.favorite_list.isVisible() and screen._empty_box.isVisible()
        screen.show_git_error("Git not found; install Git first.")
        assert screen.git_status_label.isVisible()
        screen.set_favorite_repositories(())
        assert not screen.lists.isVisible()
    finally:
        screen.close()

def test_launcher_retains_journal_in_overflow(qt_app,app_settings):
    from git_visualizer.main import build_main_window
    from time import monotonic
    win=build_main_window(app_settings)
    win.show()
    try:
        qt_app.processEvents()
        pane=win.active_pane
        assert win.menuBar().isHidden() and pane.statusBar().isHidden()
        assert win.actions["journal"] in pane.start_screen.more_menu.actions()
        assert pane.start_screen.more_button.isVisible()
        deadline=monotonic()+15
        while win.runner.active_tasks() and monotonic()<deadline:
            QTest.qWait(20)
        assert not win.runner.active_tasks()
    finally:
        win.close()
