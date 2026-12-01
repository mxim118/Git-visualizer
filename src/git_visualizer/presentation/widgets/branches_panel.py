"""Левая панель: локальные и remote-tracking ветки, создание, переключение и upstream.

Виджет не запускает Git. Список веток, признак текущей, настроенный upstream и
Ahead/Behind приходят из ``BranchService``; нажатия кнопок только испускают
сигналы: создание, переключение, назначение и снятие upstream выполняет
MainWindow через Application Services. Имя новой ветки и начальный коммит
собирает отдельное окно ``CreateBranchDialog``, выбор upstream — отдельное окно
``UpstreamDialog``; панель лишь открывает их.

Remote-tracking ветки в MVP показываются без переключения: создание tracking
branch не реализовано. Кнопки «Удалить» и «Переименовать» — заглушки без
функциональности. Незакоммиченные изменения панель не трогает — безопасность
переключения обеспечивает Git.

Ahead/Behind показываются только для локальной ветки с настроенным upstream:
``Ahead N / Behind M`` в строке ветки и в её подсказке — расхождение с
remote-tracking ref на момент последнего Fetch. Те же данные для текущей ветки
выводятся справа от её имени в верхней панели (``TopBar``). Отсутствующий
upstream и исчезнувшая («gone») remote-tracking ветка — отдельные состояния;
вместо 0/0 выводится пояснение.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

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

from git_visualizer.domain.models import (
    Branch,
    BranchTrackingStatus,
    Commit,
    Remote,
)
from git_visualizer.presentation.dialogs.create_branch_dialog import (
    CreateBranchDialog,
)
from git_visualizer.presentation.dialogs.upstream_dialog import UpstreamDialog

_EMPTY_ITEM_TEXT = "(нет)"
_STUB_TOOLTIP = "Функция пока не реализована."


class BranchesPanel(QWidget):
    """Список веток, upstream и кнопки действий над ветками.

    ``create_branch_requested(name, start_point)`` — создать ветку от текущего
    ``HEAD`` (``start_point is None``) или от выбранного коммита. Значения
    приходят из окна создания ветки. ``switch_branch_requested`` — переключиться
    на выбранную локальную ветку. ``set_upstream_requested(branch, upstream)`` и
    ``unset_upstream_requested(branch)`` — назначить выбранной локальной ветке
    remote-tracking ветку или снять связь; обе операции не зависят от HEAD.
    Все сигналы испускаются только для допустимых на уровне UI действий;
    окончательную проверку имени, существования refs и безопасность выполняет
    Application/Git. «Удалить» и «Переименовать» — заглушки: они всегда
    недоступны и ничего не делают.

    ``tracking_statuses`` в ``set_branches`` — результат
    ``BranchService.get_tracking_statuses``: имя локальной ветки → счётчики или
    ``None`` (посчитать не удалось). Отсутствие ключа при настроенном upstream
    означает, что remote-tracking ref исчез. ``None`` вместо словаря — данные
    Ahead/Behind ещё не загружены; тогда панель не утверждает, что ref исчез.
    """

    create_branch_requested = Signal(str, object)  # имя, hash коммита или None
    switch_branch_requested = Signal(str)  # имя локальной ветки
    set_upstream_requested = Signal(str, str)  # локальная ветка, upstream
    unset_upstream_requested = Signal(str)  # локальная ветка

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("branches_panel")

        self._loaded = False
        self._busy = False
        self._selected_commit: Commit | None = None
        self._branches: tuple[Branch, ...] = ()
        self._tracking: dict[str, BranchTrackingStatus | None] = {}
        self._tracking_loaded = False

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
        tracking_statuses: Mapping[str, BranchTrackingStatus | None] | None = None,
    ) -> None:
        """Заполняет панель; текущая ветка выделена, upstream — в подсказке.

        ``tracking_statuses=None`` — данные Ahead/Behind ещё не загружены.
        """
        self.tree.clear()
        branches = tuple(branches)
        remotes = tuple(remotes)
        self._branches = branches
        self._tracking = (
            dict(tracking_statuses) if tracking_statuses is not None else {}
        )
        self._tracking_loaded = tracking_statuses is not None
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
        self._tracking = {}
        self._tracking_loaded = False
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
        if not branch.is_remote and branch.upstream is not None:
            tracking = self._tracking_item_suffix(branch)
            if tracking:
                suffixes.append(tracking)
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
            detail = self._tracking_tooltip(branch)
            if detail:
                tooltip += f"\n{detail}"
        elif not branch.is_remote and self._tracking_loaded:
            tooltip += "\nUpstream не настроен."
        if branch.is_remote:
            tooltip += (
                "\nRemote-tracking ветка: в MVP показана только для просмотра."
            )
        item.setToolTip(0, tooltip)
        return item

    def _tracking_item_suffix(self, branch: Branch) -> str:
        """Краткий Ahead/Behind или причина, почему их нет."""
        if not self._tracking_loaded:
            return ""
        if branch.commit_hash is None:
            return "(Ahead/Behind недоступны)"
        if branch.name not in self._tracking:
            return "(upstream недоступен)"
        status = self._tracking[branch.name]
        if status is None:
            return "(Ahead/Behind недоступны)"
        return f"Ahead {status.ahead_count} / Behind {status.behind_count}"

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
                "Remote-tracking ветки в MVP доступны только для просмотра: "
                "создание tracking branch не реализовано."
            )
        if branch.is_current:
            return "Это текущая ветка."
        return (
            f"Переключиться на «{branch.name}». Незакоммиченные изменения не "
            "удаляются: Git откажет, если они конфликтуют с переключением."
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

    def _tracking_tooltip(self, branch: Branch) -> str:
        if not self._tracking_loaded:
            return ""
        if branch.commit_hash is None:
            return "У ветки нет коммитов: Ahead/Behind недоступны."
        if branch.name not in self._tracking:
            return "Upstream недоступен: remote-tracking ветка не найдена."
        status = self._tracking[branch.name]
        if status is None:
            return "Не удалось получить Ahead/Behind."
        return (
            f"Ahead {status.ahead_count} / Behind {status.behind_count} "
            "(на момент последнего Fetch)."
        )

    def _create_branch_dialog(self) -> CreateBranchDialog:
        """Создаёт окно создания ветки с выбранным в графе коммитом."""
        return CreateBranchDialog(commit=self._selected_commit, parent=self)

    def _create_upstream_dialog(self, branch: Branch) -> UpstreamDialog:
        """Создаёт окно выбора upstream для выбранной локальной ветки."""
        return UpstreamDialog(
            branch=branch, remote_branches=self._remote_branches(), parent=self
        )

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
