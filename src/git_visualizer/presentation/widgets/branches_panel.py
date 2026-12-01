"""Левая панель: локальные и remote-tracking ветки, создание, переключение, upstream.

Виджет не запускает Git. Список веток, признак текущей и настроенный upstream
приходят из ``BranchService``; нажатия кнопок только испускают сигналы: создание,
создание tracking branch, переключение, назначение и снятие upstream, а также
переименование и удаление веток выполняет MainWindow через Application Services.
Имя новой ветки и начальный коммит собирает отдельное окно
``CreateBranchDialog``, имя локальной tracking branch — окно
``CreateTrackingBranchDialog``, выбор upstream — отдельное окно
``UpstreamDialog``, новое имя при переименовании — ``RenameBranchDialog``;
панель лишь открывает их.

Создание tracking branch доступно из контекстного меню выбранной
remote-tracking ветки (FR-BRANCH-08, решение 61): панель предлагает короткое имя
удалённой ветки и разрешает его изменить. «Удалить» действует на выбранную
локальную ветку (кроме текущей) или на выбранную remote-tracking ветку;
подтверждение и саму Git-операцию выполняет MainWindow. «Переименовать» доступно
для любой локальной ветки. Незакоммиченные изменения панель не трогает —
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

from git_visualizer.domain.models import Branch, Commit, Remote, Tag
from git_visualizer.presentation.dialogs.create_branch_dialog import (
    CreateBranchDialog,
)
from git_visualizer.presentation.dialogs.create_tag_dialog import CreateTagDialog
from git_visualizer.presentation.dialogs.create_tracking_branch_dialog import (
    CreateTrackingBranchDialog,
)
from git_visualizer.presentation.dialogs.rename_branch_dialog import (
    RenameBranchDialog,
)
from git_visualizer.presentation.dialogs.upstream_dialog import UpstreamDialog

_EMPTY_ITEM_TEXT = "(нет)"
_EMPTY_TAGS_TEXT = "Тегов нет"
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
    ``rename_branch_requested(old_name, new_name)`` — переименовать локальную
    ветку; ``delete_branch_requested(name)`` — удалить локальную ветку;
    ``delete_remote_branch_requested(remote, branch)`` — удалить ветку на remote.
    ``create_tag_requested(tag_name, commit_hash, annotated, message)`` — создать
    lightweight/annotated-тег на выбранном коммите; ``delete_tag_requested(tag)`` —
    удалить локальный тег; ``push_tag_requested(tag)`` — отправить один тег на
    выбранный в TopBar remote; ``delete_remote_tag_requested(tag)`` — удалить тег
    на remote. Все сигналы испускаются только для допустимых на уровне UI
    действий; окончательную проверку имени, существования refs и безопасность
    выполняет Application/Git. Подтверждения удаления показывает MainWindow.
    """

    create_branch_requested = Signal(str, object)  # имя, hash коммита или None
    switch_branch_requested = Signal(str)  # имя локальной ветки
    track_branch_requested = Signal(str, str)  # remote-tracking ветка, локальное имя
    set_upstream_requested = Signal(str, str)  # локальная ветка, upstream
    unset_upstream_requested = Signal(str)  # локальная ветка
    rename_branch_requested = Signal(str, str)  # старое имя, новое имя
    delete_branch_requested = Signal(str)  # имя локальной ветки
    delete_remote_branch_requested = Signal(str, str)  # remote, короткое имя ветки
    create_tag_requested = Signal(str, str, bool, str)  # имя, коммит, annotated, текст
    delete_tag_requested = Signal(str)  # имя локального тега
    push_tag_requested = Signal(str)  # имя тега
    delete_remote_tag_requested = Signal(str)  # имя тега на remote

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("branches_panel")

        self._loaded = False
        self._busy = False
        self._selected_commit: Commit | None = None
        self._branches: tuple[Branch, ...] = ()
        self._tags: tuple[Tag, ...] = ()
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

        self.delete_button = QPushButton("Удалить", self)
        self.delete_button.setObjectName("branches_delete_button")
        self.delete_button.clicked.connect(self._request_delete)

        self.rename_button = QPushButton("Переименовать", self)
        self.rename_button.setObjectName("branches_rename_button")
        self.rename_button.clicked.connect(self._request_rename)

        # Действия над тегами — в той же панели (решения 58/61), без новой панели.
        self.create_tag_action = QAction("Создать тег…", self)
        self.create_tag_action.setObjectName("tags_create_action")
        self.create_tag_action.triggered.connect(self._request_create_tag)

        self.delete_tag_action = QAction("Удалить локальный тег…", self)
        self.delete_tag_action.setObjectName("tags_delete_local_action")
        self.delete_tag_action.triggered.connect(self._request_delete_tag)

        self.push_tag_action = QAction("Push тега…", self)
        self.push_tag_action.setObjectName("tags_push_action")
        self.push_tag_action.triggered.connect(self._request_push_tag)

        self.delete_remote_tag_action = QAction("Удалить тег на remote…", self)
        self.delete_remote_tag_action.setObjectName("tags_delete_remote_action")
        self.delete_remote_tag_action.triggered.connect(
            self._request_delete_remote_tag
        )

        self.create_tag_button = QPushButton("Создать тег", self)
        self.create_tag_button.setObjectName("tags_create_button")
        self.create_tag_button.clicked.connect(self._request_create_tag)

        self.delete_tag_button = QPushButton("Удалить тег", self)
        self.delete_tag_button.setObjectName("tags_delete_button")
        self.delete_tag_button.clicked.connect(self._request_delete_tag)

        self.push_tag_button = QPushButton("Push тега", self)
        self.push_tag_button.setObjectName("tags_push_button")
        self.push_tag_button.clicked.connect(self._request_push_tag)

        self.delete_remote_tag_button = QPushButton("Удалить на remote", self)
        self.delete_remote_tag_button.setObjectName("tags_delete_remote_button")
        self.delete_remote_tag_button.clicked.connect(
            self._request_delete_remote_tag
        )

        buttons = QGridLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setHorizontalSpacing(6)
        buttons.setVerticalSpacing(6)
        buttons.addWidget(self.switch_button, 0, 0)
        buttons.addWidget(self.create_button, 0, 1)
        buttons.addWidget(self.upstream_button, 1, 0, 1, 2)
        buttons.addWidget(self.delete_button, 2, 0)
        buttons.addWidget(self.rename_button, 2, 1)
        buttons.addWidget(self.create_tag_button, 3, 0, 1, 2)
        buttons.addWidget(self.delete_tag_button, 4, 0)
        buttons.addWidget(self.push_tag_button, 4, 1)
        buttons.addWidget(self.delete_remote_tag_button, 5, 0, 1, 2)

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
        tags: Iterable[Tag] = (),
    ) -> None:
        """Заполняет панель; текущая ветка выделена, upstream — в подсказке.

        Теги показываются отдельной секцией «Теги»; пустая секция — «Тегов нет».
        """
        self.tree.clear()
        branches = tuple(branches)
        remotes = tuple(remotes)
        tags = tuple(tags)
        self._branches = branches
        self._tags = tags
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
            "Теги",
            (self._tag_item(tag) for tag in tags),
            empty_text=_EMPTY_TAGS_TEXT,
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

    def select_tag(self, name: str) -> bool:
        """Выбирает тег в списке по короткому имени."""
        for item in self._tag_items():
            tag = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(tag, Tag) and tag.name == name:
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
        self._tags = ()
        self._remotes = ()
        self._update_actions()

    @property
    def selected_branch(self) -> Branch | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        branch = item.data(0, Qt.ItemDataRole.UserRole)
        return branch if isinstance(branch, Branch) else None

    @property
    def selected_tag(self) -> Tag | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        tag = item.data(0, Qt.ItemDataRole.UserRole)
        return tag if isinstance(tag, Tag) else None

    # --- внутренняя реализация ---

    def _add_group(
        self,
        title: str,
        items: Iterable[QTreeWidgetItem],
        *,
        empty_text: str = _EMPTY_ITEM_TEXT,
    ) -> None:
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
            empty = QTreeWidgetItem([empty_text])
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
    def _tag_item(tag: Tag) -> QTreeWidgetItem:
        suffix = "  (annotated)" if tag.is_annotated else ""
        item = QTreeWidgetItem([tag.name + suffix])
        item.setData(0, Qt.ItemDataRole.UserRole, tag)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        lines = [tag.ref_name]
        if tag.target_commit_hash is not None:
            lines.append(f"Коммит: {tag.target_commit_hash[:12]}")
        else:
            lines.append("Тег не указывает на коммит")
        if tag.subject:
            lines.append(tag.subject)
        lines.append(
            "Lightweight-тег" if not tag.is_annotated else "Annotated-тег"
        )
        item.setToolTip(0, "\n".join(lines))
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

    def _tag_items(self) -> tuple[QTreeWidgetItem, ...]:
        return tuple(
            item
            for item in self._branch_items()
            if isinstance(item.data(0, Qt.ItemDataRole.UserRole), Tag)
        )

    def _remote_branches(self) -> tuple[Branch, ...]:
        return tuple(branch for branch in self._branches if branch.is_remote)

    def _update_actions(self) -> None:
        ready = self._loaded and not self._busy
        branch = self.selected_branch
        tag = self.selected_tag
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
        self.rename_button.setEnabled(
            ready and branch is not None and not branch.is_remote
        )
        self.rename_button.setToolTip(self._rename_tooltip(ready, branch))
        self.delete_button.setEnabled(self._can_delete(ready, branch))
        self.delete_button.setToolTip(self._delete_tooltip(ready, branch))

        can_create_tag = ready and self._selected_commit is not None
        for action in (self.create_tag_action, self.create_tag_button):
            action.setEnabled(can_create_tag)
        self.create_tag_button.setToolTip(
            self._create_tag_tooltip(ready)
        )
        can_manage_tag = ready and tag is not None
        for action in (self.delete_tag_action, self.delete_tag_button):
            action.setEnabled(can_manage_tag)
        self.delete_tag_button.setToolTip(
            self._tag_action_tooltip(
                ready, tag, action="Удалить локальный тег", needs_remote=False
            )
        )
        can_push_tag = can_manage_tag and bool(self._remotes)
        for action in (self.push_tag_action, self.push_tag_button):
            action.setEnabled(can_push_tag)
        self.push_tag_button.setToolTip(
            self._tag_action_tooltip(
                ready, tag, action="отправить тег на выбранный remote", needs_remote=True
            )
        )
        for action in (
            self.delete_remote_tag_action,
            self.delete_remote_tag_button,
        ):
            action.setEnabled(can_push_tag)
        self.delete_remote_tag_button.setToolTip(
            self._tag_action_tooltip(
                ready,
                tag,
                action="удалить тег на выбранном remote",
                needs_remote=True,
            )
        )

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

    def _rename_tooltip(self, ready: bool, branch: Branch | None) -> str:
        if not self._loaded:
            return "Репозиторий ещё не загружен."
        if self._busy:
            return "Выполняется операция с ветками…"
        if branch is None:
            return "Выберите локальную ветку в списке."
        if branch.is_remote:
            return "Переименовываются только локальные ветки."
        return (
            f"Переименовать локальную ветку «{branch.name}». Upstream и HEAD "
            "сохраняются по правилам Git; сеть не используется."
        )

    def remote_branch_target(self, branch: Branch) -> tuple[str, str] | None:
        """Remote и короткое имя ветки для выбранной remote-tracking ветки.

        Возвращает ``None``, если remote-tracking ветка не относится ни к одному
        настроенному remote. Префикс выбирается по самому длинному имени remote,
        потому что Git разрешает ``/`` в имени remote (``a/b/feature``).
        """
        if not branch.is_remote:
            return None
        for remote in sorted(
            self._remotes, key=lambda item: len(item.name), reverse=True
        ):
            prefix = f"{remote.name}/"
            if branch.name.startswith(prefix):
                short_name = branch.name[len(prefix):]
                if short_name:
                    return remote.name, short_name
        return None

    def _can_delete(self, ready: bool, branch: Branch | None) -> bool:
        if not ready or branch is None:
            return False
        if branch.is_remote:
            return self.remote_branch_target(branch) is not None
        return not branch.is_current

    def _delete_tooltip(self, ready: bool, branch: Branch | None) -> str:
        if not self._loaded:
            return "Репозиторий ещё не загружен."
        if self._busy:
            return "Выполняется операция с ветками…"
        if branch is None:
            return "Выберите локальную или remote-tracking ветку в списке."
        if branch.is_remote:
            target = self.remote_branch_target(branch)
            if target is None:
                return (
                    "Remote этой ветки не настроен: удаление на сервере "
                    "недоступно."
                )
            remote, short_name = target
            return (
                f"Удалить ветку «{short_name}» на remote «{remote}». "
                "Потребуется подтверждение; локальные ветки не удаляются."
            )
        if branch.is_current:
            return (
                "Текущую ветку удалить нельзя. Переключитесь на другую ветку, "
                "затем повторите."
            )
        return (
            f"Удалить локальную ветку «{branch.name}». Git удалит её, только "
            "если она слита; принудительное удаление (-D) недоступно."
        )

    def _create_branch_dialog(self) -> CreateBranchDialog:
        """Создаёт окно создания ветки с выбранным в графе коммитом."""
        return CreateBranchDialog(commit=self._selected_commit, parent=self)

    def _create_upstream_dialog(self, branch: Branch) -> UpstreamDialog:
        """Создаёт окно выбора upstream для выбранной локальной ветки."""
        return UpstreamDialog(
            branch=branch, remote_branches=self._remote_branches(), parent=self
        )

    def _create_rename_dialog(self, branch: Branch) -> RenameBranchDialog:
        """Создаёт окно переименования выбранной локальной ветки."""
        return RenameBranchDialog(branch=branch, parent=self)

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

    def _create_tag_tooltip(self, ready: bool) -> str:
        if not self._loaded:
            return "Репозиторий ещё не загружен."
        if self._busy:
            return "Выполняется операция с тегами…"
        if self._selected_commit is None:
            return "Выберите коммит в графе, чтобы создать на нём тег."
        return (
            "Создать lightweight или annotated-тег на выбранном коммите "
            f"{self._selected_commit.short_hash}. Имя проверит Git."
        )

    def _tag_action_tooltip(
        self,
        ready: bool,
        tag: Tag | None,
        *,
        action: str,
        needs_remote: bool,
    ) -> str:
        if not self._loaded:
            return "Репозиторий ещё не загружен."
        if self._busy:
            return "Выполняется операция с тегами…"
        if tag is None:
            return "Выберите тег в секции «Теги»."
        if needs_remote and not self._remotes:
            return "В репозитории не настроен ни один remote."
        if needs_remote:
            suffix = (
                "Remote выбирается в верхней панели. Потребуется подтверждение."
                if "удалить" in action
                else "Remote выбирается в верхней панели."
            )
        else:
            suffix = "Сеть не используется."
        return f"{action.capitalize()} «{tag.name}». {suffix}"

    def _create_context_menu(self, branch: Branch) -> QMenu:
        """Контекстное меню remote-tracking ветки (решение 61)."""
        menu = QMenu(self.tree)
        menu.setObjectName("branches_context_menu")
        menu.addAction(self.track_branch_action)
        return menu

    def _create_tag_context_menu(self) -> QMenu:
        """Контекстное меню тега: создание, удаление, Push (решения 58/61)."""
        menu = QMenu(self.tree)
        menu.setObjectName("tags_context_menu")
        menu.addAction(self.create_tag_action)
        menu.addAction(self.delete_tag_action)
        menu.addAction(self.push_tag_action)
        menu.addAction(self.delete_remote_tag_action)
        return menu

    def _show_context_menu(self, position: QPoint) -> None:
        item = self.tree.itemAt(position)
        if item is None:
            return
        payload = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(payload, Tag):
            self.tree.setCurrentItem(item)
            menu = self._create_tag_context_menu()
        elif isinstance(payload, Branch) and payload.is_remote:
            # Действие относится к ветке под курсором, даже если она не была выбрана.
            self.tree.setCurrentItem(item)
            menu = self._create_context_menu(payload)
        else:
            return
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

    def _request_rename(self) -> None:
        branch = self.selected_branch
        if branch is None or not self.rename_button.isEnabled():
            return
        dialog = self._create_rename_dialog(branch)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_name = dialog.branch_name
        if new_name and new_name != branch.name:
            self.rename_branch_requested.emit(branch.name, new_name)

    def _request_delete(self) -> None:
        branch = self.selected_branch
        if branch is None or not self.delete_button.isEnabled():
            return
        if branch.is_remote:
            target = self.remote_branch_target(branch)
            if target is not None:
                remote, short_name = target
                self.delete_remote_branch_requested.emit(remote, short_name)
            return
        self.delete_branch_requested.emit(branch.name)

    def _create_tag_dialog(self, commit: Commit) -> CreateTagDialog:
        """Создаёт окно создания тега для выбранного коммита."""
        return CreateTagDialog(commit=commit, parent=self)

    def _request_create_tag(self, _checked: bool = False) -> None:
        commit = self._selected_commit
        if commit is None or not self._loaded or self._busy:
            return
        dialog = self._create_tag_dialog(commit=commit)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.create_tag_requested.emit(
            dialog.tag_name, commit.hash, dialog.annotated, dialog.message
        )

    def _request_delete_tag(self, _checked: bool = False) -> None:
        tag = self.selected_tag
        if tag is None or not self.delete_tag_button.isEnabled():
            return
        self.delete_tag_requested.emit(tag.name)

    def _request_push_tag(self, _checked: bool = False) -> None:
        tag = self.selected_tag
        if tag is None or not self.push_tag_button.isEnabled():
            return
        self.push_tag_requested.emit(tag.name)

    def _request_delete_remote_tag(self, _checked: bool = False) -> None:
        tag = self.selected_tag
        if tag is None or not self.delete_remote_tag_button.isEnabled():
            return
        self.delete_remote_tag_requested.emit(tag.name)
