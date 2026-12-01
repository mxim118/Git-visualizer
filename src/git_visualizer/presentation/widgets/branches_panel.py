"""Левая панель: локальные и remote-tracking ветки, создание, переключение и upstream.

Виджет не запускает Git. Список веток, признак текущей и настроенный upstream
приходят из ``BranchService``; нажатия кнопок только испускают сигналы: создание,
создание tracking branch, переключение, назначение и снятие upstream выполняет
MainWindow через Application Services. Имя новой ветки и начальный коммит
собирает отдельное окно ``CreateBranchDialog``, имя локальной tracking branch —
окно ``CreateTrackingBranchDialog``, выбор upstream — отдельное окно
``UpstreamDialog``; панель лишь открывает их.

Создание tracking branch доступно из контекстного меню выбранной
remote-tracking ветки (FR-BRANCH-08, решение 61): панель предлагает короткое имя
удалённой ветки и разрешает его изменить. Кнопки «Удалить» и «Переименовать» —
заглушки без функциональности. Незакоммиченные изменения панель не трогает —
безопасность переключения обеспечивает Git.

Ahead/Behind в списке не отображаются: они показываются только для текущей ветки
в верхней панели (``TopBar``). В подсказке строки ветки остаётся только имя
настроенного upstream.
"""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QLabel,
    QMenu,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.models import Branch, Commit, Remote
from git_visualizer.presentation.dialogs.create_branch_dialog import (
    CreateBranchDialog,
)
from git_visualizer.presentation.dialogs.create_tracking_branch_dialog import (
    CreateTrackingBranchDialog,
)
from git_visualizer.presentation.dialogs.upstream_dialog import UpstreamDialog

_EMPTY_ITEM_TEXT = "(нет)"
_STUB_TOOLTIP = "Функция пока не реализована."
_REMOTE_TREE_TOOLTIP = (
    "Remote-tracking ветка: создайте локальную tracking branch в контекстном меню."
)


class BranchesPanel(QWidget):
    """Список веток, upstream и кнопки действий над ветками.

    ``create_branch_requested(name, start_point)`` — создать ветку от текущего
    ``HEAD`` (``start_point is None``) или от выбранного коммита. Значения
    приходят из окна создания ветки. ``switch_branch_requested`` — переключиться
    на выбранную локальную ветку. ``track_branch_requested(remote_branch,
    local_name)`` — создать локальную ветку, отслеживающую выбранную
    remote-tracking ветку, и переключиться на неё (FR-BRANCH-08); значения
    приходят из контекстного меню и окна создания tracking branch.
    ``set_upstream_requested(branch, upstream)`` и
    ``unset_upstream_requested(branch)`` — назначить выбранной локальной ветке
    remote-tracking ветку или снять связь; обе операции не зависят от HEAD.
    Все сигналы испускаются только для допустимых на уровне UI действий;
    окончательную проверку имени, существования refs и безопасность выполняет
    Application/Git. «Удалить» и «Переименовать» — заглушки: они всегда
    недоступны и ничего не делают.
    """

    create_branch_requested = Signal(str, object)  # имя, hash коммита или None
    switch_branch_requested = Signal(str)  # имя локальной ветки
    track_branch_requested = Signal(str, str)  # remote-tracking ветка, локальное имя
    set_upstream_requested = Signal(str, str)  # локальная ветка, upstream
    unset_upstream_requested = Signal(str)  # локальная ветка

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("branches_panel")

        self._loaded = False
        self._busy = False
        self._selected_commit: Commit | None = None
        self._branches: tuple[Branch, ...] = ()
        self._remotes: tuple[Remote, ...] = ()

        title = QLabel("Ветки и remote")
        title.setObjectName("branches_panel_title")
        title.setStyleSheet("font-weight: 600;")

        self.tree = QTreeWidget(self)
        self.tree.setObjectName("branches_tree")
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.currentItemChanged.connect(self._on_current_item_changed)
        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)

        self.track_branch_action = QAction(
            "Создать локальную tracking branch…", self
        )
        self.track_branch_action.setObjectName("branches_track_action")
        self.track_branch_action.triggered.connect(self._request_track)

        self.switch_button = QPushButton("Переключиться", self)
        self.switch_button.setObjectName("branches_switch_button")
        self.switch_button.clicked.connect(self._request_switch)

        self.create_button = QPushButton("Создать", self)
        self.create_button.setObjectName("branches_create_button")
        self.create_button.clicked.connect(self._request_create)

        self.upstream_button = QPushButton("Настроить upstream", self)
        self.upstream_button.setObjectName("branches_upstream_button")
        self.upstream_button.clicked.connect(self._request_upstream)

        # Заглушки: функциональность удаления и переименования не реализована.
        self.delete_button = QPushButton("Удалить", self)
        self.delete_button.setObjectName("branches_delete_button")
        self.delete_button.setToolTip(_STUB_TOOLTIP)
        self.delete_button.setEnabled(False)

        self.rename_button = QPushButton("Переименовать", self)
        self.rename_button.setObjectName("branches_rename_button")
        self.rename_button.setToolTip(_STUB_TOOLTIP)
        self.rename_button.setEnabled(False)

        buttons = QGridLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setHorizontalSpacing(6)
        buttons.setVerticalSpacing(6)
        buttons.addWidget(self.switch_button, 0, 0)
        buttons.addWidget(self.create_button, 0, 1)
        buttons.addWidget(self.upstream_button, 1, 0, 1, 2)
        buttons.addWidget(self.delete_button, 2, 0)
        buttons.addWidget(self.rename_button, 2, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(title)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)

        self.clear()

    # --- публичный интерфейс ---

    def set_branches(
        self,
        branches: Iterable[Branch],
        remotes: Iterable[Remote] = (),
    ) -> None:
        """Заполняет панель; текущая ветка выделена, upstream — в подсказке."""
        self.tree.clear()
        branches = tuple(branches)
        remotes = tuple(remotes)
        self._branches = branches
        self._remotes = remotes
        self._loaded = True

        self._add_group(
            "Локальные ветки",
            (
                self._branch_item(branch)
                for branch in branches
                if not branch.is_remote
            ),
        )
        self._add_group(
            "Удалённые ветки",
            (
                self._branch_item(branch)
                for branch in branches
                if branch.is_remote
            ),
        )
        self._add_group(
            "Remote",
            (self._remote_item(remote) for remote in remotes),
        )
        self.tree.expandAll()
        self._update_actions()

    def set_selected_commit(self, commit: Commit | None) -> None:
        """Запоминает коммит, от которого можно создать ветку в окне создания.

        ``None`` — в графе ничего не выбрано: окно предложит текущий ``HEAD``.
        """
        self._selected_commit = commit
        self._update_actions()

    def set_busy(self, busy: bool) -> None:
        """Блокирует действия, пока выполняется операция с ветками."""
        self._busy = busy
        self._update_actions()

    def select_branch(self, name: str, *, remote: bool = False) -> bool:
        """Выбирает ветку в списке (например, для теста или будущих действий)."""
        for item in self._branch_items():
            branch = item.data(0, Qt.ItemDataRole.UserRole)
            if (
                isinstance(branch, Branch)
                and branch.name == name
                and branch.is_remote is remote
            ):
                self.tree.setCurrentItem(item)
                return True
        return False

    def clear(self) -> None:
        """Сбрасывает панель (репозиторий закрыт или ещё не загружен)."""
        self.tree.clear()
        self._loaded = False
        self._busy = False
        self._selected_commit = None
        self._branches = ()
        self._remotes = ()
        self._update_actions()

    @property
    def selected_branch(self) -> Branch | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        branch = item.data(0, Qt.ItemDataRole.UserRole)
        return branch if isinstance(branch, Branch) else None

    # --- внутренняя реализация ---

    def _add_group(self, title: str, items: Iterable[QTreeWidgetItem]) -> None:
        group = QTreeWidgetItem([title])
        font = group.font(0)
        font.setBold(True)
        group.setFont(0, font)
        # Группа — только заголовок, не ветка: выбор на ней действий не включает.
        group.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.tree.addTopLevelItem(group)

        children = list(items)
        if children:
            group.addChildren(children)
        else:
            empty = QTreeWidgetItem([_EMPTY_ITEM_TEXT])
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            empty.setForeground(0, self.palette().placeholderText())
            group.addChild(empty)
        group.setExpanded(True)

    def _branch_item(self, branch: Branch) -> QTreeWidgetItem:
        suffixes: list[str] = []
        if branch.is_current:
            suffixes.append("(текущая)")
        elif branch.commit_hash is None:
            suffixes.append("(коммитов нет)")
        text = branch.name + "".join(f"  {suffix}" for suffix in suffixes)
        item = QTreeWidgetItem([text])
        item.setData(0, Qt.ItemDataRole.UserRole, branch)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        if branch.is_current:
            font = item.font(0)
            font.setBold(True)
            item.setFont(0, font)
        tooltip = branch.ref_name
        if branch.upstream:
            tooltip += f"\nОтслеживает: {branch.upstream}"
        if branch.is_remote:
            tooltip += f"\n{_REMOTE_TREE_TOOLTIP}"
        item.setToolTip(0, tooltip)
        return item

    @staticmethod
    def _remote_item(remote: Remote) -> QTreeWidgetItem:
        item = QTreeWidgetItem([remote.name])
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        lines = [remote.name]
        if remote.fetch_url:
            lines.append(f"Fetch: {remote.fetch_url}")
        if remote.push_url:
            lines.append(f"Push: {remote.push_url}")
        item.setToolTip(0, "\n".join(lines))
        return item

    def _branch_items(self) -> tuple[QTreeWidgetItem, ...]:
        items: list[QTreeWidgetItem] = []
        for index in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(index)
            for child_index in range(group.childCount()):
                items.append(group.child(child_index))
        return tuple(items)

    def _remote_branches(self) -> tuple[Branch, ...]:
        return tuple(branch for branch in self._branches if branch.is_remote)

    def _update_actions(self) -> None:
        ready = self._loaded and not self._busy
        branch = self.selected_branch
        self.create_button.setEnabled(ready)
        self.create_button.setToolTip(self._create_tooltip(ready))
        self.switch_button.setEnabled(
            ready
            and branch is not None
            and not branch.is_remote
            and not branch.is_current
        )
        self.switch_button.setToolTip(self._switch_tooltip(branch))
        self.track_branch_action.setEnabled(self._can_track(ready, branch))
        self.track_branch_action.setToolTip(self._track_tooltip(ready, branch))
        self.upstream_button.setEnabled(
            ready and branch is not None and not branch.is_remote
        )
        self.upstream_button.setToolTip(self._upstream_tooltip(branch))

    def _create_tooltip(self, ready: bool) -> str:
        if not self._loaded:
            return "Репозиторий ещё не загружен."
        if self._busy:
            return "Выполняется операция с ветками…"
        if self._selected_commit is not None:
            return (
                "Открыть окно создания ветки от текущего HEAD или от "
                f"выбранного коммита {self._selected_commit.short_hash}."
            )
        return "Открыть окно создания ветки от текущего HEAD."

    @staticmethod
    def _switch_tooltip(branch: Branch | None) -> str:
        if branch is None:
            return "Выберите локальную ветку в списке."
        if branch.is_remote:
            return (
                "Remote-tracking ветку нельзя переключить напрямую: создайте "
                "локальную tracking branch в контекстном меню."
            )
        if branch.is_current:
            return "Это текущая ветка."
        return (
            f"Переключиться на «{branch.name}». Незакоммиченные изменения не "
            "удаляются: Git откажет, если они конфликтуют с переключением."
        )

    @staticmethod
    def _can_track(ready: bool, branch: Branch | None) -> bool:
        return (
            ready
            and branch is not None
            and branch.is_remote
            and branch.commit_hash is not None
        )

    def _track_tooltip(self, ready: bool, branch: Branch | None) -> str:
        if not self._loaded:
            return "Репозиторий ещё не загружен."
        if self._busy:
            return "Выполняется операция с ветками…"
        if branch is None:
            return "Выберите remote-tracking ветку в списке."
        if not branch.is_remote:
            return "Tracking branch создаётся только из remote-tracking ветки."
        if branch.commit_hash is None:
            return "У выбранной remote-tracking ветки нет коммитов."
        return (
            f"Создать локальную ветку, отслеживающую «{branch.name}», и "
            "переключиться на неё. Сеть не используется."
        )

    @staticmethod
    def _upstream_tooltip(branch: Branch | None) -> str:
        if branch is None:
            return "Выберите локальную ветку в списке."
        if branch.is_remote:
            return "Upstream настраивается только у локальных веток."
        return (
            f"Настроить upstream для «{branch.name}» или снять текущий. "
            "Операция не зависит от HEAD, сеть не используется."
        )

    def _create_branch_dialog(self) -> CreateBranchDialog:
        """Создаёт окно создания ветки с выбранным в графе коммитом."""
        return CreateBranchDialog(commit=self._selected_commit, parent=self)

    def _create_upstream_dialog(self, branch: Branch) -> UpstreamDialog:
        """Создаёт окно выбора upstream для выбранной локальной ветки."""
        return UpstreamDialog(
            branch=branch, remote_branches=self._remote_branches(), parent=self
        )

    def suggested_local_name(self, branch: Branch) -> str:
        """Короткое имя remote-ветки — предложение имени локальной ветки.

        Имя remote может содержать ``/`` (Git это допускает), поэтому префикс
        выбирается по самому длинному настроенному remote. Если remote уже не
        настроен, а remote-tracking ref остался, отбрасывается первый компонент
        короткого имени (``origin/feature/x`` → ``feature/x``).
        """
        for remote in sorted(
            self._remotes, key=lambda item: len(item.name), reverse=True
        ):
            prefix = f"{remote.name}/"
            if branch.name.startswith(prefix):
                return branch.name[len(prefix):]
        _remote, separator, short_name = branch.name.partition("/")
        return short_name if separator and short_name else branch.name

    def _create_tracking_dialog(self, branch: Branch) -> CreateTrackingBranchDialog:
        """Создаёт окно создания tracking branch с предложенным именем."""
        return CreateTrackingBranchDialog(
            remote_branch=branch,
            suggested_name=self.suggested_local_name(branch),
            parent=self,
        )

    def _create_context_menu(self, branch: Branch) -> QMenu:
        """Контекстное меню remote-tracking ветки (решение 61)."""
        menu = QMenu(self.tree)
        menu.setObjectName("branches_context_menu")
        menu.addAction(self.track_branch_action)
        return menu

    def _show_context_menu(self, position: QPoint) -> None:
        item = self.tree.itemAt(position)
        if item is None:
            return
        branch = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(branch, Branch) or not branch.is_remote:
            return
        # Действие относится к ветке под курсором, даже если она не была выбрана.
        self.tree.setCurrentItem(item)
        menu = self._create_context_menu(branch)
        menu.exec(self.tree.viewport().mapToGlobal(position))
        menu.deleteLater()

    def _on_current_item_changed(
        self, current: QTreeWidgetItem | None, previous: QTreeWidgetItem | None
    ) -> None:
        self._update_actions()

    def _on_item_double_clicked(
        self, item: QTreeWidgetItem, _column: int
    ) -> None:
        branch = item.data(0, Qt.ItemDataRole.UserRole)
        if (
            isinstance(branch, Branch)
            and not branch.is_remote
            and not branch.is_current
            and self._loaded
            and not self._busy
        ):
            self.tree.setCurrentItem(item)
            self.switch_branch_requested.emit(branch.name)

    def _request_create(self) -> None:
        if not self.create_button.isEnabled():
            return
        dialog = self._create_branch_dialog()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.create_branch_requested.emit(dialog.branch_name, dialog.start_point)

    def _request_switch(self) -> None:
        branch = self.selected_branch
        if branch is None or not self.switch_button.isEnabled():
            return
        self.switch_branch_requested.emit(branch.name)

    def _request_track(self, _checked: bool = False) -> None:
        branch = self.selected_branch
        if branch is None or not self.track_branch_action.isEnabled():
            return
        dialog = self._create_tracking_dialog(branch)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        local_name = dialog.branch_name
        if local_name:
            self.track_branch_requested.emit(branch.name, local_name)

    def _request_upstream(self) -> None:
        branch = self.selected_branch
        if branch is None or not self.upstream_button.isEnabled():
            return
        dialog = self._create_upstream_dialog(branch)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.unset_requested:
            self.unset_upstream_requested.emit(branch.name)
            return
        upstream = dialog.selected_upstream
        if upstream:
            self.set_upstream_requested.emit(branch.name, upstream)
