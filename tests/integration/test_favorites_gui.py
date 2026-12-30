"""FR-REPO-14: real Windows directory identity and public UI routes."""
from pathlib import Path
from PySide6.QtCore import QPoint, QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from git_visualizer.domain.models.favorite_repository import FavoriteMutation, FavoriteRepository
from git_visualizer.domain.models.repository_location import DirectoryIdentity, RepositoryLocation
from git_visualizer.main import build_main_window
from git_visualizer.presentation.settings import AppSettings
from git_visualizer.presentation.widgets.graph_view import GraphViewState
from .test_gui_main_flow import wait_until
from .test_repository_tabs import ui_open, window


def close_current(win,qt_app,count):
    assert win.request_close_pane(win.active_pane)
    wait_until(qt_app,lambda: win.tab_count==count and not win._pending_closes,timeout=40)


def focus(widget,qt_app):
    widget.window().activateWindow()
    qt_app.processEvents()
    widget.setFocus()
    qt_app.processEvents()


def favorite_listing(win,qt_app):
    screen=win.active_pane.start_screen
    screen.lists.setCurrentIndex(1)
    qt_app.processEvents()
    assert screen.favorite_list.isVisible()
    return screen.favorite_list


def activate_favorite(win,qt_app):
    listing=favorite_listing(win,qt_app)
    assert listing.count()>0
    listing.setCurrentRow(0)
    focus(listing,qt_app)
    QTest.keyClick(listing,Qt.Key.Key_Return)


def test_tab_menu_alias_recents_removal_restart_and_keyboard(window,qt_app,app_settings,monkeypatch,make_repo):
    win,errors=window
    root=make_repo("Репозиторий A")
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    picked=[]
    def select_tab_menu():
        menu=QApplication.activePopupWidget()
        if isinstance(menu,QMenu):
            action=menu.actions()[0]
            picked.append(action.text())
            QTest.mouseClick(menu,Qt.MouseButton.LeftButton,pos=menu.actionGeometry(action).center())
    def cancel_popup():
        menu=QApplication.activePopupWidget()
        if isinstance(menu,QMenu):
            menu.close()
    QTimer.singleShot(0,select_tab_menu)
    QTimer.singleShot(2000,cancel_popup)
    win.tab_bar.customContextMenuRequested.emit(win.tab_bar.tabRect(0).center())
    assert picked==["Добавить в избранное"]
    expected=FavoriteRepository.from_location(pane.controller.location)
    assert app_settings.favorite_repositories()==(expected,)
    assert win.actions["favorite"].text()=="Убрать из избранного"
    nested=root/"nested"
    nested.mkdir()
    ui_open(win,qt_app,monkeypatch,nested,1)
    assert win.active_pane is pane and app_settings.favorite_repositories()==(expected,)
    close_current(win,qt_app,0)
    screen=win.active_pane.start_screen
    assert screen.favorite_repositories==(expected,) and screen.recent_repositories==(str(root),)
    screen.recent_remove_button.click()
    assert app_settings.recent_repositories()==() and screen.favorite_repositories==(expected,)
    assert screen.recent_section.isHidden()
    wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=30)
    win.close()
    wait_until(qt_app,lambda:not win.isVisible(),timeout=30)
    settings2=AppSettings(QSettings(app_settings._settings.fileName(),QSettings.Format.IniFormat))
    reopened=build_main_window(settings2)
    monkeypatch.setattr(reopened,"_confirm",lambda *a:True)
    reopened.show()
    try:
        wait_until(qt_app,lambda: reopened.active_pane.start_screen.favorite_list.count()==1,timeout=25)
        assert reopened.active_pane.start_screen.recent_repositories==()
        activate_favorite(reopened,qt_app)
        wait_until(qt_app,lambda:reopened.tab_count==1 and reopened.active_pane.workspace_page.workspace_data is not None,timeout=45)
        assert expected.matches(reopened.active_pane.controller.location)
        close_current(reopened,qt_app,0)
        listing=favorite_listing(reopened,qt_app)
        listing.setCurrentRow(0)
        focus(listing,qt_app)
        QTest.keyClick(listing,Qt.Key.Key_Delete)
        assert settings2.favorite_repositories()==()
        assert root.is_dir() and (root/"file0.txt").is_file()
        assert not errors
    finally:
        wait_until(qt_app,lambda:not reopened.runner.active_tasks(),timeout=60)
        reopened.close()
        wait_until(qt_app,lambda:not reopened.isVisible(),timeout=60)


def test_missing_then_replaced_worktree_requires_confirmation(window,qt_app,app_settings,monkeypatch,make_repo,tmp_path):
    win,errors=window
    root=make_repo("replace")
    ui_open(win,qt_app,monkeypatch,root,1)
    win.actions["favorite"].trigger()
    old=app_settings.favorite_repositories()[0]
    old_head=win.active_pane.controller.repository.head_commit
    close_current(win,qt_app,0)
    wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=30)
    old_view=GraphViewState(zoom=1.77,center_x=555,center_y=777)
    app_settings.set_graph_view_state(old.path,old_view)
    assert app_settings.graph_view_state(old.path)==old_view
    notices=[]
    monkeypatch.setattr(win.active_pane,"_show_notice",lambda *a:notices.append(a))
    root.rename(tmp_path/"moved-original")
    # Startup/return to StartScreen can mark a missing object using only
    # filesystem evidence; no extra Git invocation is required for the list.
    journal_before=win.git_journal.snapshot()
    win.sync_favorites(check=True)
    wait_until(qt_app,lambda: win._favorite_scan is None and win.active_pane.start_screen.favorite_list.item(0).text().startswith('Недоступно'),timeout=20)
    assert win.git_journal.snapshot()==journal_before
    activate_favorite(win,qt_app)
    wait_until(qt_app,lambda: bool(notices) and not win._pending_open,timeout=30)
    screen=win.active_pane.start_screen
    assert win.tab_count==0 and screen.favorite_list.item(0).text().startswith("Недоступно")
    assert app_settings.favorite_repositories()==(old,)
    # A new repository at exactly the old path is a different object.
    root=make_repo("replace",commits=2)
    confirmations=[]
    def decline(*args):
        confirmations.append(args)
        return False
    monkeypatch.setattr(win,"_confirm",decline)
    activate_favorite(win,qt_app)
    wait_until(qt_app,lambda: bool(confirmations) and not win._pending_open,timeout=30)
    assert win.tab_count==0 and app_settings.favorite_repositories()==(old,)
    assert app_settings.graph_view_state(old.path)==old_view
    assert "новый объект" in confirmations[0][0].lower()
    # The same saved path through the common folder-open pipeline cannot
    # circumvent the favorite identity check.
    assert win.request_open(str(root))
    wait_until(qt_app,lambda: len(confirmations)==2 and not win._pending_open,timeout=30)
    assert win.tab_count==0 and app_settings.favorite_repositories()==(old,)
    monkeypatch.setattr(win,"_confirm",lambda *a:True)
    listing=favorite_listing(win,qt_app)
    listing.setCurrentRow(0)
    focus(listing,qt_app)
    point=listing.visualItemRect(listing.item(0)).center()
    # Qt's synthetic DblClick does not include the preceding press/release
    # that records QAbstractItemView's pressed index on a real double-click.
    QTest.mouseClick(listing.viewport(),Qt.MouseButton.LeftButton,pos=point)
    QTest.mouseDClick(listing.viewport(),Qt.MouseButton.LeftButton,pos=point)
    wait_until(qt_app,lambda: win.tab_count==1 and win.active_pane.workspace_page.workspace_data is not None,timeout=45)
    new=app_settings.favorite_repositories()[0]
    assert new.path==old.path and new.tab_key!=old.tab_key
    assert new.matches(win.active_pane.controller.location)
    assert win.active_pane.controller.repository.head_commit!=old_head
    assert app_settings.graph_view_state(old.path) is None
    assert win.active_pane._preferred_graph_view!=old_view
    assert (tmp_path/"moved-original"/".git").is_dir() and not errors


def test_replaced_git_dir_same_worktree_is_not_opened_without_confirmation(window,qt_app,app_settings,monkeypatch,make_repo,git,tmp_path):
    win,errors=window
    root=make_repo("metadata")
    ui_open(win,qt_app,monkeypatch,root,1)
    win.actions["favorite"].trigger()
    old=app_settings.favorite_repositories()[0]
    close_current(win,qt_app,0)
    wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=30)
    (root/".git").rename(tmp_path/"former-git-dir")
    git(root,"init","-q")
    git(root,"symbolic-ref","HEAD","refs/heads/main")
    (root/"new.txt").write_text("new metadata")
    git(root,"add","--",".")
    git(root,"-c","user.name=Test","-c","user.email=test@example.com","-c","commit.gpgsign=false","commit","-qm","new metadata")
    confirm=[]
    monkeypatch.setattr(win,"_confirm",lambda *a:confirm.append(a) or False)
    activate_favorite(win,qt_app)
    wait_until(qt_app,lambda: bool(confirm) and not win._pending_open,timeout=35)
    assert win.tab_count==0 and app_settings.favorite_repositories()==(old,)
    monkeypatch.setattr(win,"_confirm",lambda *a:True)
    activate_favorite(win,qt_app)
    wait_until(qt_app,lambda: win.tab_count==1 and win.active_pane.workspace_page.workspace_data is not None,timeout=45)
    new=app_settings.favorite_repositories()[0]
    assert new.location.worktree.key==old.location.worktree.key
    assert new.location.git_dir.key!=old.location.git_dir.key
    assert not errors and (tmp_path/"former-git-dir").is_dir()


def click_star(listing, index):
    row=listing.visualItemRect(listing.item(index))
    assert listing.isVisible() and not row.isEmpty()
    QTest.mouseClick(listing.viewport(),Qt.MouseButton.LeftButton,
                     pos=QPoint(row.right()-43,row.center().y()))


def test_recent_star_pins_verified_repository_without_opening_and_removes_from_both_lists(window,qt_app,app_settings,make_repo,git):
    win,errors=window
    repo=make_repo("Favorite by star")
    other=make_repo("Other recent")
    paths=(str(other),str(repo))
    app_settings.set_recent_repositories(paths)
    win.sync_recents()
    pane=win.active_pane
    screen=pane.start_screen
    screen.lists.setCurrentIndex(0)
    qt_app.processEvents()
    original_head=git(repo,"rev-parse","HEAD")
    original_index=(repo/".git"/"index").read_bytes()
    click_star(screen.recent_list,1)
    wait_until(qt_app,lambda:len(app_settings.favorite_repositories())==1 and not win._pending_open,timeout=30)
    entry=app_settings.favorite_repositories()[0]
    assert entry.path==str(repo) and entry.location is not None
    assert win.tab_count==0 and win.active_pane is pane and pane.controller.repository is None
    assert screen.favorite_repositories==(entry,) and screen.recent_repositories==paths
    assert screen.recent_list.item(1).data(int(Qt.ItemDataRole.UserRole)+1)==entry
    saved=AppSettings(QSettings(app_settings._settings.fileName(), QSettings.Format.IniFormat))
    assert saved.favorite_repositories()==(entry,)
    click_star(screen.recent_list,1)
    assert app_settings.favorite_repositories()==() and screen.favorite_repositories==()
    assert screen.recent_list.item(1).data(int(Qt.ItemDataRole.UserRole)+1) is None

    # Space is the same favorite action, not the existing Return/open command.
    screen.recent_list.setCurrentRow(1)
    focus(screen.recent_list,qt_app)
    QTest.keyClick(screen.recent_list,Qt.Key.Key_Space)
    wait_until(qt_app,lambda:screen.favorite_list.count()==1 and not win._pending_open,timeout=30)
    assert win.tab_count==0 and screen.recent_repositories==paths
    listing=favorite_listing(win,qt_app)
    click_star(listing,0)
    assert screen.lists.currentIndex()==1 and screen.favorite_empty.isVisible()
    assert screen.favorite_repositories==() and screen.recent_list.item(1).data(int(Qt.ItemDataRole.UserRole)+1) is None
    assert git(repo,"rev-parse","HEAD")==original_head
    assert (repo/".git"/"index").read_bytes()==original_index
    assert (repo/"file0.txt").exists()
    assert not errors


def test_recent_star_refuses_nested_missing_and_changed_repository_without_init(window,qt_app,app_settings,make_repo,tmp_path,monkeypatch):
    win,errors=window
    repo=make_repo("identity")
    nested=repo/"subdir"
    nested.mkdir()
    missing=tmp_path/"missing"
    paths=(str(nested),str(missing),str(repo))
    app_settings.set_recent_repositories(paths)
    win.sync_recents()
    owner=win.active_pane
    screen=owner.start_screen
    screen.lists.setCurrentIndex(0)
    notices=[]
    monkeypatch.setattr(owner,"action_problem",lambda *a,**kw:notices.append((a,kw)))
    for index in (0,1):
        click_star(screen.recent_list,index)
        wait_until(qt_app,lambda:len(notices)==index+1 and not win._pending_open,timeout=30)
        assert not app_settings.favorite_repositories()
    monkeypatch.setattr(win._probe,"verify_opened_directories",lambda *a:False)
    click_star(screen.recent_list,2)
    wait_until(qt_app,lambda:len(notices)==3 and not win._pending_open,timeout=30)
    assert win.tab_count==0 and owner.controller.repository is None
    assert not app_settings.favorite_repositories() and screen.recent_repositories==paths
    assert not missing.exists() and not (nested/".git").exists() and not errors


def test_linked_worktree_distinct_favorites_and_cap_no_eviction(window,qt_app,app_settings,monkeypatch,make_repo,git,tmp_path):
    win,errors=window
    main=make_repo("main")
    linked=tmp_path/"linked"
    git(main,"worktree","add","-b","side",str(linked))
    ui_open(win,qt_app,monkeypatch,main,1)
    win.actions["favorite"].trigger()
    ui_open(win,qt_app,monkeypatch,linked,2)
    win.actions["favorite"].trigger()
    first,second=app_settings.favorite_repositories()
    assert first.location.common_dir.key==second.location.common_dir.key and first.tab_key!=second.tab_key
    # The current linked favorite can be removed from its tab action;
    # neither its working tree nor the other favorite changes.
    win.actions["favorite"].trigger()
    assert app_settings.favorite_repositories()==(first,) and linked.is_dir()
    for i in range(49):
        path=tmp_path/f"synthetic-{i}"
        work=DirectoryIdentity(path=path,device=999,file_id=10001+i*3)
        metadata=DirectoryIdentity(path=path/".git",device=999,file_id=10002+i*3)
        assert app_settings.add_favorite(RepositoryLocation(worktree=work,git_dir=metadata,common_dir=metadata)) is FavoriteMutation.ADDED
    before=app_settings.favorite_repositories()
    win.sync_favorites()
    win.actions["favorite"].trigger()
    assert app_settings.favorite_repositories()==before and len(before)==50
    assert "50" in win.active_pane.statusBar().currentMessage() and not errors
