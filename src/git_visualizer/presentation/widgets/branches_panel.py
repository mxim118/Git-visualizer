"""Левая панель: локальные и remote-tracking ветки, создание и переключение.

Виджет не запускает Git. Список веток и признак текущей приходят из
``BranchService``, а нажатия кнопок только испускают сигналы: создание и
переключение выполняет MainWindow через Application Services. Имя новой ветки
и начальный коммит собирает отдельное окно ``CreateBranchDialog`` — панель
лишь открывает его. Remote-tracking ветки в MVP показываются без переключения:
создание tracking branch не реализовано. Кнопки «Удалить» и «Переименовать» —
заглушки без функциональности. Незакоммиченные изменения панель не трогает —
безопасность переключения обеспечивает Git, который отказывает, если они
конфликтуют.
"""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QLabel,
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

_EMPTY_ITEM_TEXT = "(нет)"
_STUB_TOOLTIP = "Функция пока не реализована."


class BranchesPanel(QWidget):
    """Список веток и кнопки действий над ветками.

    ``create_branch_requested(name, start_point)`` — создать ветку от текущего
    ``HEAD`` (``start_point is None``) или от выбранного коммита. Значения
    приходят из окна создания ветки. ``switch_branch_requested`` — переключиться
    на выбранную локальную ветку. Оба сигнала испускаются только для допустимых
    на уровне UI действий; окончательную проверку имени и безопасность
    переключения выполняет Application/Git. «Удалить» и «Переименовать» —
    заглушки: они всегда недоступны и ничего не делают.
    """

    create_branch_requested = Signal(str, object)  # имя, hash коммита или None
    switch_branch_requested = Signal(str)  # имя локальной ветки

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("branches_panel")

        self._loaded = False
        self._busy = False
        self._selected_commit: Commit | None = None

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

        self.switch_button = QPushButton("Переключиться", self)
        self.switch_button.setObjectName("branches_switch_button")
        self.switch_button.clicked.connect(self._request_switch)

        self.create_button = QPushButton("Создать", self)
        self.create_button.setObjectName("branches_create_button")
        self.create_button.clicked.connect(self._request_create)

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
        buttons.addWidget(self.delete_button, 1, 0)
        buttons.addWidget(self.rename_button, 1, 1)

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
        suffix = ""
        if branch.is_current:
            suffix = "  (текущая)"
        elif branch.commit_hash is None:
            suffix = "  (коммитов нет)"
        item = QTreeWidgetItem([branch.name + suffix])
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
            tooltip += (
                "\nRemote-tracking ветка: в MVP показана только для просмотра."
            )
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
                "Remote-tracking ветки в MVP доступны только для просмотра: "
                "создание tracking branch не реализовано."
            )
        if branch.is_current:
            return "Это текущая ветка."
        return (
            f"Переключиться на «{branch.name}». Незакоммиченные изменения не "
            "удаляются: Git откажет, если они конфликтуют с переключением."
        )

    def _create_branch_dialog(self) -> CreateBranchDialog:
        """Создаёт окно создания ветки с выбранным в графе коммитом."""
        return CreateBranchDialog(commit=self._selected_commit, parent=self)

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
