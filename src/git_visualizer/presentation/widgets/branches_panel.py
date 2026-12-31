"""Левая панель: локальные и remote-tracking ветки, теги, создание и действия.

Виджет не запускает Git. Список веток, признак текущей и настроенный upstream
приходят из ``BranchService``; действия только испускают сигналы: создание,
создание tracking branch, переключение, назначение и снятие upstream, а также
переименование и удаление веток выполняет MainWindow через Application Services.
Имя новой ветки и начальный коммит собирает отдельное окно
``CreateBranchDialog``, имя локальной tracking branch — окно
``CreateTrackingBranchDialog``, выбор upstream — отдельное окно
``UpstreamDialog``, новое имя при переименовании — ``RenameBranchDialog``;
панель лишь открывает их.

Внизу панели остались только «Создать ветку» и «Создать тег»: остальные действия
вынесены в контекстное меню по правому клику на ветке или теге. Меню локальной
ветки: «Переключиться», «Настроить upstream», «Переименовать», «Удалить»; меню
remote-tracking ветки: создание локальной tracking branch (FR-BRANCH-08) и
«Удалить»; меню тега: «Показать на графе», удаление локального тега, Push и
удаление на remote (решения 58/61). «Показать на графе» только передаёт полный
ref тега в MainWindow: навигацию и догрузку истории выполняет он. «Удалить»
действует на выбранную локальную ветку (кроме текущей) или на выбранную
remote-tracking ветку; подтверждение и саму Git-операцию выполняет MainWindow.
«Переименовать» доступно для любой локальной ветки. Незакоммиченные изменения
панель не трогает — безопасность переключения обеспечивает Git.

Ahead/Behind в списке не отображаются: они показываются только для текущей ветки
в верхней панели (``TopBar``). В подсказке строки ветки остаётся только имя
настроенного upstream.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from collections.abc import Iterable, Mapping
from functools import lru_cache

from git_visualizer.presentation.widgets.action_menu import ActionMenu, paint_icon
from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QPen, QPainter, QPixmap
from git_visualizer.presentation.theme import colors
from git_visualizer.presentation.typography import mono_font
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog, QLineEdit,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStyle,
    QStyleOptionViewItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.models import Branch, Commit, Remote, Tag
from git_visualizer.presentation.dialogs.branch_comparison_dialog import BranchComparisonDialog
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


@lru_cache(maxsize=32)
def _branch_icon(color: str, local: bool) -> QIcon:
    pm = QPixmap(32,32)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if local:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(8,8),4,4)
    else:
        paint_icon(p,"graph",QRectF(1,1,14,14),color)
    p.end()
    return QIcon(pm)


class _BranchesTree(QTreeWidget):
    """Native tree interaction with one continuous selection background per row."""

    def drawRow(self, painter, option, index):  # noqa: N802
        state = option.state
        selectable = bool(index.flags() & Qt.ItemFlag.ItemIsSelectable)
        selected = selectable and self.selectionModel().isSelected(index)
        hovered = selectable and bool(state & QStyle.StateFlag.State_MouseOver)
        if selected or hovered:
            c = colors()
            token = ("selected_focus" if self.hasFocus() or hovered else "selected") if selected else "hover"
            row = QRectF(option.rect)
            row.setLeft(1)
            row.setRight(self.viewport().width()-1)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(c[token]))
            painter.drawRoundedRect(row,4,4)
            painter.restore()
        # The base draws the content and native tree interactions, never a
        # second item/indentation highlight or a dotted focus frame.
        opt = QStyleOptionViewItem(option)
        opt.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver |
                       QStyle.StateFlag.State_HasFocus | QStyle.StateFlag.State_KeyboardFocusChange)
        opt.backgroundBrush = QBrush(Qt.BrushStyle.NoBrush)
        super().drawRow(painter,opt,index)

    def drawBranches(self, painter, rect, index):  # noqa: N802
        if not self.model().hasChildren(index):
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(colors()["muted"]), 1.4, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap))
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        x = rect.left()+self.indentation()/2 if rtl else rect.right()-self.indentation()/2
        y = rect.center().y()
        if self.isExpanded(index):
            points = (QPointF(x-3.5,y-1.5), QPointF(x,y+2), QPointF(x+3.5,y-1.5))
        else:
            d = -1 if rtl else 1
            points = (QPointF(x-1.5*d,y-3.5), QPointF(x+2*d,y), QPointF(x-1.5*d,y+3.5))
        painter.drawLine(points[0],points[1])
        painter.drawLine(points[1],points[2])
        painter.restore()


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
    на remote; ``show_tag_on_graph_requested(full_ref)`` — показать тег на графе.
    Полный ref (``refs/tags/<name>``) передаётся вместо отображаемого имени,
    поэтому выбор не зависит от совпадения коротких имён. Все сигналы
    испускаются только для допустимых на уровне UI действий; окончательную
    проверку имени, существования refs и безопасность выполняет
    Application/Git. Подтверждения удаления показывает MainWindow.
    """

    create_branch_requested = Signal(str, object)  # имя, hash коммита или None
    switch_branch_requested = Signal(str)  # имя локальной ветки
    lease_requested = Signal(str)
    rebase_requested = Signal(str)
    compare_branches_requested = Signal(object)  # tuple of full refs
    merge_branch_requested = Signal(str)  # полный refs/heads/<name>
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
    show_tag_on_graph_requested = Signal(str)  # полный refs/tags/<name>

    branch_reveal_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("branch_drawer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self._loaded = False
        self._busy = False
        self._selected_commit: Commit | None = None
        self._branches: tuple[Branch, ...] = ()
        self._tags: tuple[Tag, ...] = ()
        self._remotes: tuple[Remote, ...] = ()
        self._tags_group: QTreeWidgetItem | None = None
        self._graph_lane_colors: dict[str, str] = {}

        title = QLabel(tr('Ветки и remote'))
        title.setObjectName("branches_panel_title")
        title.setProperty("typographyRole", "heading")
        title.setStyleSheet("font-weight: 600;")

        self.tree = _BranchesTree(self)
        self.tree.setObjectName("branches_tree")
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.tree.setSelectionBehavior(QTreeWidget.SelectionBehavior.SelectRows)
        self.tree.setAlternatingRowColors(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setIconSize(QSize(16,16))
        self.tree.setMouseTracking(True)
        self.tree.currentItemChanged.connect(self._on_current_item_changed)
        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)

        self.track_branch_action = QAction(
            tr('Создать локальную tracking branch…'), self
        )
        self.track_branch_action.setObjectName("branches_track_action")
        self.track_branch_action.triggered.connect(self._request_track)

        # Действия над ветками живут в контекстном меню: в панели остались
        # только создание ветки и создание тега.
        self.reveal_branch_action = QAction(tr('Показать на графе'), self)
        self.reveal_branch_action.triggered.connect(self._reveal_selected_branch)
        self.switch_branch_action = QAction(tr('Переключиться'), self)
        self.switch_branch_action.setObjectName("branches_switch_action")
        self.switch_branch_action.triggered.connect(self._request_switch)
        self.lease_reason = lambda: ""
        self.lease_action = QAction(tr('Принудительно отправить с проверкой…'), self)
        self.lease_action.setObjectName("branches_lease_push_action")
        self.lease_action.triggered.connect(self._request_lease)
        self.rebase_reason = lambda: ""
        self.rebase_action = QAction(tr('Перебазировать текущую на эту…'), self)
        self.rebase_action.setObjectName("branches_rebase_action")
        self.rebase_action.triggered.connect(self._request_rebase)

        self.compare_branches_action = QAction(tr('Сравнить ветки…'), self)
        self.compare_branches_action.setObjectName("branches_compare_action")
        self.compare_branches_action.triggered.connect(self._request_compare_branches)

        self.merge_branch_action = QAction(tr('Слить в текущую ветку'), self)
        self.merge_branch_action.setObjectName("branches_merge_action")
        self.merge_branch_action.triggered.connect(self._request_merge)

        self.upstream_action = QAction(tr('Настроить upstream'), self)
        self.upstream_action.setObjectName("branches_upstream_action")
        self.upstream_action.triggered.connect(self._request_upstream)

        self.rename_branch_action = QAction(tr('Переименовать'), self)
        self.rename_branch_action.setObjectName("branches_rename_action")
        self.rename_branch_action.triggered.connect(self._request_rename)

        self.delete_branch_action = QAction(tr('Удалить'), self)
        self.delete_branch_action.setObjectName("branches_delete_action")
        self.delete_branch_action.triggered.connect(self._request_delete)

        self.create_button = QPushButton(tr('Создать ветку'), self)
        self.create_button.setObjectName("branches_create_button")
        self.create_button.clicked.connect(self._request_create)

        # Действия над тегами — в той же панели (решения 58/61), без новой панели.
        self.show_tag_on_graph_action = QAction(tr('Показать на графе'), self)
        self.show_tag_on_graph_action.setObjectName("tags_show_on_graph_action")
        self.show_tag_on_graph_action.triggered.connect(
            self._request_show_tag_on_graph
        )

        self.delete_tag_action = QAction(tr('Удалить локальный тег…'), self)
        self.delete_tag_action.setObjectName("tags_delete_local_action")
        self.delete_tag_action.triggered.connect(self._request_delete_tag)

        self.push_tag_action = QAction(tr('Push тега…'), self)
        self.push_tag_action.setObjectName("tags_push_action")
        self.push_tag_action.triggered.connect(self._request_push_tag)

        self.delete_remote_tag_action = QAction(tr('Удалить тег на remote…'), self)
        self.delete_remote_tag_action.setObjectName("tags_delete_remote_action")
        self.delete_remote_tag_action.triggered.connect(
            self._request_delete_remote_tag
        )

        self.create_tag_button = QPushButton(tr('Создать тег'), self)
        self.create_tag_button.setObjectName("tags_create_button")
        self.create_tag_button.clicked.connect(self._request_create_tag)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(6)
        buttons.addWidget(self.create_button)
        buttons.addWidget(self.create_tag_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(title)
        self.filter_edit = QLineEdit(self)
        self.filter_edit.setObjectName("branches_filter")
        self.filter_edit.setPlaceholderText(tr('Найти ветку или тег…'))
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._filter_rows)
        layout.addWidget(self.filter_edit)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)

        self.clear()

    # --- публичный интерфейс ---

    def set_branches(
        self,
        branches: Iterable[Branch],
        remotes: Iterable[Remote] = (),
        tags: Iterable[Tag] = (),
        *, preserve_selection: bool = False, lane_colors: Mapping[str,str] | None = None,
    ) -> None:
        """Заполняет панель; текущая ветка выделена, upstream — в подсказке.

        Теги показываются отдельной секцией «Теги»; пустая секция — «Тегов нет».
        """
        selected = self.tree.currentItem() if preserve_selection else None
        def key(item):
            value = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(value, (Branch, Tag)):
                return value.ref_name
            return (item.parent().text(0), item.text(0)) if item.parent() else None
        previous_key = key(selected) if selected is not None else None
        expanded = {self.tree.topLevelItem(i).text(0): self.tree.topLevelItem(i).isExpanded()
                    for i in range(self.tree.topLevelItemCount())} if preserve_selection else {}
        self.tree.clear()
        branches = tuple(branches)
        remotes = tuple(remotes)
        tags = tuple(tags)
        self._branches = branches
        self._tags = tags
        self._remotes = remotes
        self._graph_lane_colors = dict(lane_colors or {})
        self._loaded = True

        self._add_group(
            tr('Локальные ветки'),
            (
                self._branch_item(branch)
                for branch in branches
                if not branch.is_remote
            ),
        )
        self._add_group(
            tr('Удалённые ветки'),
            (
                self._branch_item(branch)
                for branch in branches
                if branch.is_remote
            ),
        )
        self._tags_group = self._add_group(
            tr('Теги'),
            (self._tag_item(tag) for tag in tags),
            empty_text=tr(_EMPTY_TAGS_TEXT),
        )
        self._add_group(
            "Remote",
            (self._remote_item(remote) for remote in remotes),
        )
        self.tree.expandAll()
        self._filter_rows(self.filter_edit.text())
        if preserve_selection:
            for i in range(self.tree.topLevelItemCount()):
                group = self.tree.topLevelItem(i)
                group.setExpanded(expanded.get(group.text(0), True))
            item = next((item for item in self._branch_items() if previous_key is not None and key(item) == previous_key), None)
            if item is not None:
                self.tree.setCurrentItem(item)
            elif previous_key is not None:
                self.tree.setToolTip(tr('Выбранная ссылка недоступна'))
            else:
                self.tree.setToolTip('')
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

    def select_tag_ref(self, full_ref: str) -> bool:
        """Выбирает тег по полному ref и раскрывает секцию «Теги».

        Используется выбором метки тега на графе: короткое имя неоднозначно,
        если список тегов показывается частично, а полный ref однозначно
        указывает на конкретную строку. Список прокручивается к строке, чтобы
        выбор был виден и в длинной секции.
        """
        for item in self._tag_items():
            tag = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(tag, Tag) and tag.ref_name == full_ref:
                if self._tags_group is not None:
                    self._tags_group.setExpanded(True)
                self.tree.setCurrentItem(item)
                self.tree.scrollToItem(
                    item, QAbstractItemView.ScrollHint.PositionAtCenter
                )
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
        self._tags_group = None
        self._graph_lane_colors.clear()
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
        empty_text: str | None = None,
    ) -> QTreeWidgetItem:
        group = QTreeWidgetItem([title])
        group.setFont(0, mono_font(group.font(0)))
        # Группа — только заголовок, не ветка: выбор на ней действий не включает.
        group.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.tree.addTopLevelItem(group)

        children = list(items)
        if children:
            group.addChildren(children)
        else:
            empty = QTreeWidgetItem([tr(_EMPTY_ITEM_TEXT) if empty_text is None else empty_text])
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            empty.setForeground(0, self.palette().placeholderText())
            group.addChild(empty)
        group.setExpanded(True)
        return group

    def _branch_item(self, branch: Branch) -> QTreeWidgetItem:
        suffixes: list[str] = []
        if branch.is_current:
            suffixes.append(tr('(текущая)'))
        elif branch.commit_hash is None:
            suffixes.append(tr('(коммитов нет)'))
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
            tooltip += tr('\nОтслеживает: {0}', branch.upstream)
        if branch.is_remote:
            tooltip += f"\n{tr(_REMOTE_TREE_TOOLTIP)}"
        item.setToolTip(0, tooltip)
        self._update_branch_icon(item, branch)
        return item

    def _update_branch_icon(self, item, branch):
        actual = self._graph_lane_colors.get(branch.commit_hash)
        item.setIcon(0, _branch_icon(actual or colors()["muted"], not branch.is_remote))
        item.setData(0, Qt.ItemDataRole.AccessibleDescriptionRole,
                     tr('Цвет дорожки на графе') if actual else tr('Вершина вне загруженного графа'))

    def set_graph_lane_colors(self, lane_colors: Mapping[str,str]):
        if self._graph_lane_colors != lane_colors:
            self._graph_lane_colors = dict(lane_colors)
            self.refresh_appearance()

    def refresh_appearance(self):
        # Update existing icons without re-creating rows or losing selection.
        for item in self._branch_items():
            branch = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(branch, Branch):
                self._update_branch_icon(item, branch)
        self.tree.viewport().update()

    @staticmethod
    def _tag_item(tag: Tag) -> QTreeWidgetItem:
        suffix = "  (annotated)" if tag.is_annotated else ""
        item = QTreeWidgetItem([tag.name + suffix])
        item.setData(0, Qt.ItemDataRole.UserRole, tag)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        lines = [tag.ref_name]
        if tag.target_commit_hash is not None:
            lines.append(tr('Коммит: {0}', tag.target_commit_hash[:12]))
        else:
            lines.append(tr('Тег не указывает на коммит'))
        if tag.subject:
            lines.append(tag.subject)
        lines.append(
            tr('Lightweight-тег') if not tag.is_annotated else tr('Annotated-тег')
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

        # В панели — только создание ветки и тега; остальное — в меню.
        self.create_button.setEnabled(ready)
        self.create_button.setToolTip(self._create_tooltip(ready))
        can_create_tag = ready and self._selected_commit is not None
        self.create_tag_button.setEnabled(can_create_tag)
        self.create_tag_button.setToolTip(self._create_tag_tooltip(ready))

        can_switch = (
            ready
            and branch is not None
            and not branch.is_remote
            and not branch.is_current
        )
        eligible = self._comparison_refs()
        compare_allowed = bool(ready and branch and branch.is_comparable and branch.ref_name in eligible and len(eligible) >= 2)
        self.compare_branches_action.setEnabled(compare_allowed)
        self.compare_branches_action.setToolTip(
            tr('Сравнить вершины двух веток без изменения репозитория.') if compare_allowed else
            tr('Нужны две доступные локальные или remote-tracking ветки с коммитами.'))
        self.switch_branch_action.setEnabled(can_switch)
        self.merge_branch_action.setEnabled(
            can_switch
            and branch.commit_hash is not None
            and any(
                not target.is_remote and target.is_current and target.commit_hash is not None
                for target in self._branches
            )
        )
        self.switch_branch_action.setToolTip(self._switch_tooltip(branch))
        self.track_branch_action.setEnabled(self._can_track(ready, branch))
        self.track_branch_action.setToolTip(self._track_tooltip(ready, branch))
        can_manage_upstream = (
            ready and branch is not None and not branch.is_remote
        )
        self.upstream_action.setEnabled(can_manage_upstream)
        self.upstream_action.setToolTip(self._upstream_tooltip(branch))
        can_rename = ready and branch is not None and not branch.is_remote
        self.rename_branch_action.setEnabled(can_rename)
        self.rename_branch_action.setToolTip(self._rename_tooltip(ready, branch))
        self.delete_branch_action.setEnabled(self._can_delete(ready, branch))
        self.delete_branch_action.setToolTip(self._delete_tooltip(ready, branch))

        can_manage_tag = ready and tag is not None
        # Навигация по графу ничего не меняет в Git, поэтому доступна и во время
        # операции: занятость блокирует только изменяющие действия над тегом.
        self.show_tag_on_graph_action.setEnabled(self._loaded and tag is not None)
        self.show_tag_on_graph_action.setToolTip(self._show_tag_tooltip(tag))
        self.delete_tag_action.setEnabled(can_manage_tag)
        self.delete_tag_action.setToolTip(
            self._tag_action_tooltip(
                ready, tag, action=tr('Удалить локальный тег'), needs_remote=False
            )
        )
        can_push_tag = can_manage_tag and bool(self._remotes)
        self.push_tag_action.setEnabled(can_push_tag)
        self.push_tag_action.setToolTip(
            self._tag_action_tooltip(
                ready,
                tag,
                action=tr('отправить тег на выбранный remote'),
                needs_remote=True,
            )
        )
        self.delete_remote_tag_action.setEnabled(can_push_tag)
        self.delete_remote_tag_action.setToolTip(
            self._tag_action_tooltip(
                ready,
                tag,
                action=tr('удалить тег на выбранном remote'),
                needs_remote=True,
                confirmation=True,
            )
        )

    def _create_tooltip(self, ready: bool) -> str:
        if not self._loaded:
            return tr('Репозиторий ещё не загружен.')
        if self._busy:
            return tr('Выполняется операция с ветками…')
        if self._selected_commit is not None:
            return (
                tr('Открыть окно создания ветки от текущего HEAD или от выбранного коммита {0}.', self._selected_commit.short_hash)
            )
        return tr('Открыть окно создания ветки от текущего HEAD.')

    @staticmethod
    def _switch_tooltip(branch: Branch | None) -> str:
        if branch is None:
            return tr('Выберите локальную ветку в списке.')
        if branch.is_remote:
            return (
                tr('Remote-tracking ветку нельзя переключить напрямую: создайте локальную tracking branch в контекстном меню.')
            )
        if branch.is_current:
            return tr('Это текущая ветка.')
        return (
            tr('Переключиться на «{0}». Незакоммиченные изменения не удаляются: Git откажет, если они конфликтуют с переключением.', branch.name)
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
            return tr('Репозиторий ещё не загружен.')
        if self._busy:
            return tr('Выполняется операция с ветками…')
        if branch is None:
            return tr('Выберите remote-tracking ветку в списке.')
        if not branch.is_remote:
            return tr('Tracking branch создаётся только из remote-tracking ветки.')
        if branch.commit_hash is None:
            return tr('У выбранной remote-tracking ветки нет коммитов.')
        return (
            tr('Создать локальную ветку, отслеживающую «{0}», и переключиться на неё. Сеть не используется.', branch.name)
        )

    @staticmethod
    def _upstream_tooltip(branch: Branch | None) -> str:
        if branch is None:
            return tr('Выберите локальную ветку в списке.')
        if branch.is_remote:
            return tr('Upstream настраивается только у локальных веток.')
        return (
            tr('Настроить upstream для «{0}» или снять текущий. Операция не зависит от HEAD, сеть не используется.', branch.name)
        )

    def _rename_tooltip(self, ready: bool, branch: Branch | None) -> str:
        if not self._loaded:
            return tr('Репозиторий ещё не загружен.')
        if self._busy:
            return tr('Выполняется операция с ветками…')
        if branch is None:
            return tr('Выберите локальную ветку в списке.')
        if branch.is_remote:
            return tr('Переименовываются только локальные ветки.')
        return (
            tr('Переименовать локальную ветку «{0}». Upstream и HEAD сохраняются по правилам Git; сеть не используется.', branch.name)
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
            return tr('Репозиторий ещё не загружен.')
        if self._busy:
            return tr('Выполняется операция с ветками…')
        if branch is None:
            return tr('Выберите локальную или remote-tracking ветку в списке.')
        if branch.is_remote:
            target = self.remote_branch_target(branch)
            if target is None:
                return (
                    tr('Remote этой ветки не настроен: удаление на сервере недоступно.')
                )
            remote, short_name = target
            return (
                tr('Удалить ветку «{0}» на remote «{1}». Потребуется подтверждение; локальные ветки не удаляются.', short_name, remote)
            )
        if branch.is_current:
            return (
                tr('Текущую ветку удалить нельзя. Переключитесь на другую ветку, затем повторите.')
            )
        return (
            tr('Удалить локальную ветку «{0}». Git удалит её, только если она слита; принудительное удаление (-D) недоступно.', branch.name)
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
            return tr('Репозиторий ещё не загружен.')
        if self._busy:
            return tr('Выполняется операция с тегами…')
        if self._selected_commit is None:
            return tr('Выберите коммит в графе, чтобы создать на нём тег.')
        return (
            tr('Создать lightweight или annotated-тег на выбранном коммите {0}. Имя проверит Git.', self._selected_commit.short_hash)
        )

    def _show_tag_tooltip(self, tag: Tag | None) -> str:
        if tag is None:
            return tr('Выберите тег в секции «Теги».')
        if tag.target_commit_hash is None:
            return (
                tr('Тег «{0}» не указывает на коммит: показать его на графе нельзя.', tag.name)
            )
        return (
            tr('Показать коммит тега «{0}» в центре графа и выделить его метку. История догружается при необходимости.', tag.name)
        )

    def _tag_action_tooltip(
        self,
        ready: bool,
        tag: Tag | None,
        *,
        action: str,
        needs_remote: bool,
        confirmation: bool = False,
    ) -> str:
        if not self._loaded:
            return tr('Репозиторий ещё не загружен.')
        if self._busy:
            return tr('Выполняется операция с тегами…')
        if tag is None:
            return tr('Выберите тег в секции «Теги».')
        if needs_remote and not self._remotes:
            return tr('В репозитории не настроен ни один remote.')
        if needs_remote:
            suffix = (
                tr('Remote выбирается в верхней панели. Потребуется подтверждение.')
                if confirmation
                else tr('Remote выбирается в верхней панели.')
            )
        else:
            suffix = tr('Сеть не используется.')
        return f"{action.capitalize()} «{tag.name}». {suffix}"

    def _filter_rows(self, text):
        query = text.strip().casefold()
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            any_visible = False
            for j in range(group.childCount()):
                item = group.child(j)
                visible = not query or query in item.text(0).casefold()
                item.setHidden(not visible)
                any_visible |= visible
            group.setHidden(not any_visible and bool(query))
            if query and any_visible:
                group.setExpanded(True)

    def _reveal_selected_branch(self):
        branch = self.selected_branch
        if branch is not None and branch.commit_hash:
            self.branch_reveal_requested.emit(branch.commit_hash)

    def _add_reveal_action(self, menu):
        if self.selected_branch is not None and self.selected_branch.commit_hash:
            menu.attach(self.reveal_branch_action, "graph")

    def show_ref_menu(self, ref_name, global_pos):
        for item in (*self._branch_items(), *self._tag_items()):
            value = item.data(0, Qt.ItemDataRole.UserRole)
            if getattr(value, "ref_name", None) != ref_name:
                continue
            self.tree.setCurrentItem(item)
            if isinstance(value, Tag):
                menu = self._create_tag_context_menu()
            elif isinstance(value, Branch):
                menu = self._create_remote_branch_context_menu() if value.is_remote else self._create_local_branch_context_menu()
            else:
                return
            self._exec_menu(menu,global_pos)
            menu.deleteLater()
            return

    def _create_local_branch_context_menu(self) -> QMenu:
        """Контекстное меню локальной ветки."""
        menu = ActionMenu(self.tree)
        menu.setObjectName("branches_local_context_menu")
        self._add_reveal_action(menu)
        menu.attach(self.switch_branch_action, "switch")
        menu.attach(self.compare_branches_action, "compare")
        menu.addSeparator()
        menu.setToolTipsVisible(True)
        branch = self.selected_branch
        if branch is not None and not branch.is_remote and not branch.is_current:
            menu.attach(self.merge_branch_action, "merge")
            reason = self.rebase_reason()
            allowed = self.merge_branch_action.isEnabled() and not reason
            self.rebase_action.setEnabled(allowed)
            self.rebase_action.setToolTip("" if allowed else reason or tr('Нужны две локальные ветки с коммитами.'))
            menu.setToolTipsVisible(True)
            menu.attach(self.rebase_action, "rebase", danger=True)
        if branch is not None and branch.is_current and not branch.is_remote:
            reason = self.lease_reason()
            allowed = self._loaded and not self._busy and bool(branch.commit_hash and branch.upstream) and not reason
            self.lease_action.setEnabled(allowed)
            self.lease_action.setToolTip("" if allowed else reason or tr('Нужны локальный HEAD и настроенный upstream. Проверьте настройку; при необходимости выполните Fetch вручную.'))
            menu.setToolTipsVisible(True)
            menu.attach(self.lease_action, "force", danger=True)
        menu.attach(self.upstream_action, "link")
        menu.addSeparator()
        menu.attach(self.rename_branch_action, "edit")
        menu.addSeparator()
        menu.attach(self.delete_branch_action, "trash", danger=True)
        return menu

    def _create_remote_branch_context_menu(self) -> QMenu:
        """Контекстное меню remote-tracking ветки (решение 61)."""
        menu = ActionMenu(self.tree)
        menu.setObjectName("branches_remote_context_menu")
        self._add_reveal_action(menu)
        menu.attach(self.track_branch_action, "create")
        menu.attach(self.compare_branches_action, "compare")
        menu.setToolTipsVisible(True)
        menu.addSeparator()
        menu.attach(self.delete_branch_action, "trash", danger=True)
        return menu

    def _create_tag_context_menu(self) -> QMenu:
        """Контекстное меню тега: переход к графу и действия над тегом."""
        menu = ActionMenu(self.tree)
        menu.setObjectName("tags_context_menu")
        menu.attach(self.show_tag_on_graph_action, "graph")
        menu.addSeparator()
        menu.attach(self.delete_tag_action, "trash", danger=True)
        menu.attach(self.push_tag_action, "push")
        menu.attach(self.delete_remote_tag_action, "trash", danger=True)
        return menu

    def _show_context_menu(self, position: QPoint) -> None:
        item = self.tree.itemAt(position)
        if item is None:
            return
        payload = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(payload, Tag):
            self.tree.setCurrentItem(item)
            menu = self._create_tag_context_menu()
        elif isinstance(payload, Branch):
            # Действие относится к ветке под курсором, даже если она не была выбрана.
            self.tree.setCurrentItem(item)
            menu = (
                self._create_remote_branch_context_menu()
                if payload.is_remote
                else self._create_local_branch_context_menu()
            )
        else:
            return
        self._exec_menu(menu, self.tree.viewport().mapToGlobal(position))
        menu.deleteLater()

    def _exec_menu(self, menu: QMenu, position: QPoint) -> None:
        """Показывает контекстное меню; отдельный метод — точка подмены в тестах."""
        menu.exec(position)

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

    def _request_switch(self, _checked: bool = False) -> None:
        branch = self.selected_branch
        if branch is None or not self.switch_branch_action.isEnabled():
            return
        self.switch_branch_requested.emit(branch.name)

    def _request_lease(self, _checked=False):
        branch = self.selected_branch
        if (branch and branch.is_current and not branch.is_remote and branch.upstream and branch.commit_hash
                and self._loaded and not self._busy and not self.lease_reason()):
            self.lease_requested.emit(branch.ref_name)

    def _comparison_refs(self):
        return tuple(branch.ref_name for branch in self._branches
                     if branch.is_comparable)

    def _create_branch_comparison_dialog(self, base_ref):
        return BranchComparisonDialog(base_ref, self._comparison_refs(), parent=self)

    def _request_compare_branches(self, _checked=False):
        branch = self.selected_branch
        if branch is None or not branch.is_comparable or not self.compare_branches_action.isEnabled():
            return
        branches = self._branches
        dialog = self._create_branch_comparison_dialog(branch.ref_name)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            refs = dialog.refs
            if self._loaded and self._branches is branches and all(ref in self._comparison_refs() for ref in refs):
                self.compare_branches_requested.emit(refs)
        dialog.deleteLater()

    def _request_rebase(self, _checked=False):
        branch = self.selected_branch
        if (branch is not None and not branch.is_remote and not branch.is_current
                and self.merge_branch_action.isEnabled() and not self.rebase_reason()):
            self.rebase_requested.emit(branch.ref_name)

    def _request_merge(self, _checked: bool = False) -> None:
        branch = self.selected_branch
        if branch is not None and self.merge_branch_action.isEnabled():
            self.merge_branch_requested.emit(branch.ref_name)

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

    def _request_upstream(self, _checked: bool = False) -> None:
        branch = self.selected_branch
        if branch is None or not self.upstream_action.isEnabled():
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

    def _request_rename(self, _checked: bool = False) -> None:
        branch = self.selected_branch
        if branch is None or not self.rename_branch_action.isEnabled():
            return
        dialog = self._create_rename_dialog(branch)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_name = dialog.branch_name
        if new_name and new_name != branch.name:
            self.rename_branch_requested.emit(branch.name, new_name)

    def _request_delete(self, _checked: bool = False) -> None:
        branch = self.selected_branch
        if branch is None or not self.delete_branch_action.isEnabled():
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
        if tag is None or not self.delete_tag_action.isEnabled():
            return
        self.delete_tag_requested.emit(tag.name)

    def _request_show_tag_on_graph(self, _checked: bool = False) -> None:
        tag = self.selected_tag
        if tag is None or not self.show_tag_on_graph_action.isEnabled():
            return
        # Полный ref, а не короткое имя: только он однозначно определяет тег.
        self.show_tag_on_graph_requested.emit(tag.ref_name)

    def _request_push_tag(self, _checked: bool = False) -> None:
        tag = self.selected_tag
        if tag is None or not self.push_tag_action.isEnabled():
            return
        self.push_tag_requested.emit(tag.name)

    def _request_delete_remote_tag(self, _checked: bool = False) -> None:
        tag = self.selected_tag
        if tag is None or not self.delete_remote_tag_action.isEnabled():
            return
        self.delete_remote_tag_requested.emit(tag.name)
