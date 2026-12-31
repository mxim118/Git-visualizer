"""Choose an existing repository record, or continue to the native folder picker.

The dialog only displays saved settings data. The owner performs all verification,
adoption, favorite mutations and Git operations through the established paths.
"""
from __future__ import annotations
from git_visualizer.localization import tr

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QTabWidget, QVBoxLayout, QWidget

from git_visualizer.domain.models.favorite_repository import FavoriteRepository
from git_visualizer.presentation.settings import normalize_path_key
from git_visualizer.presentation.theme import toned_style
from git_visualizer.presentation.widgets.action_menu import command_icon
from git_visualizer.presentation.widgets.start_screen import RepositoryList, style_repository_history_tabs
from git_visualizer.presentation.widgets.window_style import style_dialog_button, large_dialog_layout


class RepositoryChooser(QDialog):
    favorite_add_requested = Signal(str)
    favorite_remove_requested = Signal(object)
    recent_remove_requested = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("repository_chooser")
        self.setWindowTitle(tr('Открыть репозиторий'))
        self.setModal(True)
        self.resize(690,420)
        self.choice: tuple[str,str | FavoriteRepository | None] | None = None
        self._favorites_by_path = {}
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("repository_chooser_tabs")
        self.recent_list,self.recent_empty = self._section(False)
        self.favorite_list,self.favorite_empty = self._section(True)
        style_repository_history_tabs(self.tabs,compact=True)

        self.browse_button = QPushButton(tr('Открыть папку…'),self)
        self.browse_button.setObjectName("repository_chooser_browse")
        style_dialog_button(self.browse_button, role="primary")
        self.browse_button.setIcon(command_icon("open"))
        self.browse_button.setAutoDefault(False)
        self.browse_button.clicked.connect(self._browse)
        cancel = QPushButton(tr('Отмена'),self)
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)

        hint = QLabel(tr('Выберите репозиторий из списка или откройте другую папку.'),self)
        hint.setWordWrap(True)
        toned_style(hint,"color: #64748b;")
        self.pending_label = QLabel(tr('Проверка избранного…'),self)
        toned_style(self.pending_label,"color: #64748b;")
        self.pending_label.hide()
        footer = QHBoxLayout()
        footer.addWidget(self.pending_label,1)
        footer.addStretch(1)
        footer.addWidget(cancel)
        footer.addWidget(self.browse_button)
        layout = large_dialog_layout(self)
        layout.addWidget(hint)
        layout.addWidget(self.tabs,1)
        layout.addLayout(footer)
        self.tabs.setCurrentIndex(0)
        self.recent_list.setFocus(Qt.FocusReason.OtherFocusReason)

    def _section(self,favorites):
        page = QWidget(self.tabs)
        listing = RepositoryList(page,compact=False)
        listing.setObjectName("chooser_favorite_list" if favorites else "chooser_recent_list")
        listing.setAccessibleName(tr('Избранные репозитории') if favorites else tr('Недавние репозитории'))
        listing.refresh_appearance()
        # One click on a row opens it; star press/release is consumed by
        # RepositoryList before any activation. Enter and trailing arrow work too.
        for signal in (listing.itemClicked,listing.itemActivated,listing.trailing_open):
            signal.connect(lambda item,k=favorites: self._choose_item(item,k))
        listing.favorite_add.connect(self.favorite_add_requested)
        listing.favorite_remove.connect(self.favorite_remove_requested)
        def remove():
            item=listing.currentItem()
            if item is not None and listing.isEnabled():
                value=item.data(Qt.ItemDataRole.UserRole)
                (self.favorite_remove_requested if favorites else self.recent_remove_requested).emit(value)
        listing.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        listing.customContextMenuRequested.connect(
            lambda pos: listing.show_history_menu(pos,favorites=favorites,remove=remove))
        delete = QAction(tr('Убрать запись из списка'),listing)
        delete.setShortcut(QKeySequence(Qt.Key.Key_Delete))
        delete.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        delete.setAutoRepeat(False)
        delete.triggered.connect(remove)
        listing.addAction(delete)

        empty = QLabel(tr('Нажмите звезду рядом с репозиторием в недавних.') if favorites
                       else tr('Недавних репозиториев пока нет.'),page)
        empty.setWordWrap(True)
        toned_style(empty,"color: #64748b;")
        body = QVBoxLayout(page)
        body.setContentsMargins(0,2,0,0)
        body.setSpacing(0)
        body.addWidget(empty)
        body.addWidget(listing,1)
        self.tabs.addTab(page,tr('Избранные') if favorites else tr('Недавние'))
        return listing,empty

    def set_recent_repositories(self,paths):
        paths=tuple(path for path in paths if path.strip())
        self.recent_list.set_recent_paths(paths,self._favorites_by_path)
        self.recent_empty.setVisible(not paths)
        self.recent_list.setVisible(bool(paths))

    def set_favorite_repositories(self,entries,unavailable):
        self._favorites_by_path={normalize_path_key(entry.path):entry for entry in entries}
        self.recent_list.set_recent_favorites(self._favorites_by_path)
        self.favorite_list.set_favorite_entries(entries,unavailable)
        self.favorite_empty.setVisible(not entries)
        self.favorite_list.setVisible(bool(entries))

    def set_open_enabled(self,enabled):
        for widget in (self.recent_list,self.favorite_list,self.browse_button):
            widget.setEnabled(enabled)
        self.pending_label.setVisible(not enabled)

    def _choose_item(self,item,favorites):
        if self.choice is not None or item is None or not self.browse_button.isEnabled():
            return
        value=item.data(Qt.ItemDataRole.UserRole)
        if favorites and isinstance(value,FavoriteRepository):
            self.choice=("favorite",value)
        elif not favorites and isinstance(value,str) and value.strip():
            self.choice=("recent",value)
        else:
            return
        self.accept()

    def _browse(self):
        if self.choice is not None:
            return
        self.choice=("browse",None)
        self.accept()
