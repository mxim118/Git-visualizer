"""Виджет графа истории на QGraphicsView/QGraphicsScene.

Виджет только отображает готовую ``GraphLayout``: узлы, рёбра, refs и метаданные
коммитов приходят снаружи. Ни Git-команды, ни раскладка здесь не выполняются.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from bisect import bisect_left, bisect_right
import html
from math import ceil, floor, sqrt
from git_visualizer.presentation.theme import colors
from git_visualizer.presentation.typography import mono_font, mono_span
from git_visualizer.presentation.widgets.action_menu import ActionMenu
from git_visualizer.presentation.widgets.graph_map import GraphMap
from git_visualizer.presentation.widgets.graph_focus import EdgePicker, FocusState, FocusTarget, TraceIndex
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from time import perf_counter

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetrics, QFontMetricsF,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF, QPixmap, QRadialGradient,
    QTransform,
)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QToolButton,
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QMenu,
    QStyleOptionGraphicsItem,
    QWidget,
)
from shiboken6 import isValid

from git_visualizer.application.errors import CherryPickUnavailableError, RevertUnavailableError
from git_visualizer.application.services.graph_service import ROW_HEIGHT
from git_visualizer.domain.enums import RefKind
from git_visualizer.domain.models import Commit, GraphEdge, GraphLayout, GraphNode, RefLabel
from git_visualizer.presentation.error_texts import user_message

NODE_RADIUS = 5.4
MERGE_RADIUS_BONUS = 1.5
LABEL_FONT_SIZE = 8.0
LABEL_PADDING_X = 6.0
LABEL_PADDING_Y = 2.0
LABEL_GAP = 3.0
LABEL_OFFSET_X = 12.0
FIT_MARGIN = 28.0
SCENE_MARGIN = 80.0
MIN_ZOOM = 0.001
MAX_ZOOM = 4.0
ZOOM_STEP = 1.2
# Separate screen-space comparison anchor. It never scales like a node ring.
COMPARE_BADGE_SIZE = 18
COMPARE_BADGE_LEADER = 5
# Минимальная доля окна, которую по каждой оси занимает граф при перетаскивании.
# Граф меньше этой доли остаётся виден целиком.
MIN_VISIBLE_SHARE = 2.0 / 3.0
EMPTY_STATE_TEXT = "История пуста"

# Большая сцена строится порциями, чтобы не блокировать GUI на время создания
# тысяч QGraphicsItem. До порога включительно граф строится синхронно: это
# сохраняет простое поведение для обычных репозиториев и существующих тестов.
ASYNC_BUILD_NODE_THRESHOLD = 1000
# Бюджет одной порции. По истечении этого времени управление возвращается
# event loop, поэтому окно продолжает реагировать на ввод и перерисовку.
BUILD_CHUNK_BUDGET_SECONDS = 0.010

# Обзорный режим (LOD). Когда строка коммита занимает на экране меньше этого
# числа пикселей, отдельные элементы сцены не рисуются: кадр с тысячами
# QGraphicsItem стоит десятки и сотни миллисекунд, хотя геометрия уже
# субпиксельная. Порог выбран по замерам: на 4 px/строку обычный режим ещё
# укладывается в кадр, ниже — время кадра растёт пропорционально числу
# элементов в окне.
OVERVIEW_ROW_PIXEL_THRESHOLD = 4.0
OVERVIEW_MAX_ZOOM = OVERVIEW_ROW_PIXEL_THRESHOLD / ROW_HEIGHT
# Гистерезис выхода из обзорного режима. Переключение стоит разовой паузы
# (скрыть или показать тысячи элементов), а шаг колеса у самого порога иначе
# переключал бы режим на каждое событие.
OVERVIEW_EXIT_ZOOM = OVERVIEW_MAX_ZOOM * 1.5
# Радиус маркеров HEAD и выделения в обзорном режиме, в пикселях окна:
# в координатах сцены он зависит от масштаба.
OVERVIEW_MARKER_RADIUS_PX = 4.5
# Допуск попадания мышью по узлу в обзорном режиме, в пикселях окна.
OVERVIEW_PICK_RADIUS_PX = 10.0
EDGE_PICK_RADIUS_PX = 5.0
TRACE_DIM_OPACITY = .44
# Ниже этого масштаба подписи ref неразборчивы, но их отрисовка (самый
# дорогой примитив) остаётся, поэтому они скрываются.
LABEL_MIN_ZOOM = 0.45
# Масштаб, при котором узел коммита уже отчётливо виден. Ниже него узел
# превращается в точку размером в несколько пикселей, а подписи ref и маркер
# выделения читать нельзя; переход «Показать на графе» доводит масштаб до этого
# значения, если пользователь сильно отдалил граф.
REVEAL_MIN_ZOOM = LABEL_MIN_ZOOM * 1.01
# Окно слияния событий колеса. За один оборот приходит несколько событий, и
# если применять каждое, каждая перерисовка сцены превращается в отдельный кадр.
ZOOM_COALESCE_MS = 16

_LANE_COLORS = ("#12988e", "#7764df", "#af59d2", "#db9627", "#d9598e", "#6296df", "#639d60", "#c07a47")


@dataclass(frozen=True, slots=True)
class _LabelSpec:
    """Готовая подпись ref для отрисовки."""

    text: str
    full_name: str
    is_remote: bool
    is_current: bool
    is_tag: bool = False


@dataclass(frozen=True, slots=True)
class _OverviewRefGroup:
    """All actual ref labels at a single commit; positions are never relocated."""

    y: float
    x: float
    commit_hash: str
    labels: tuple[_LabelSpec, ...]
    fill: QColor


@dataclass(frozen=True, kw_only=True)
class GraphViewState:
    """Положение графа в окне: масштаб и центр видимой области в координатах сцены.

    Центр необязателен: в настройках прежней версии сохранялся только масштаб.
    В таком случае восстанавливается масштаб вокруг центра вписанного графа, а
    после следующего закрытия сохраняется уже точное положение.
    """

    zoom: float
    center_x: float | None = None
    center_y: float | None = None


class GraphView(QGraphicsView):
    """Отображает готовую раскладку истории; выбранный hash сообщается сигналом."""

    ref_menu_requested = Signal(str, object)
    tree_requested = Signal(str)
    reset_requested = Signal(str)
    interactive_rebase_requested = Signal(str)
    bisect_requested = Signal(str)
    reflog_requested = Signal()
    commit_selected = Signal(str)
    # Полный ref тега (``refs/tags/<name>``), по метке которого кликнули.
    tag_selected = Signal(str)
    # Испускается после того, как сцена полностью построена. Для маленьких
    # графов — синхронно из set_graph, для больших — из следующего цикла event loop.
    graph_ready = Signal()
    # Контекстное меню узла: выбрать коммит как точку A или сравнить с ней (FR-DIFF-09).
    compare_base_requested = Signal(str)
    compare_with_base_requested = Signal(str)
    amend_requested = Signal(str)
    revert_requested = Signal(object)  # Commit
    cherry_pick_availability_requested = Signal(str, object)  # hash, callback
    cherry_pick_requested = Signal(object)  # Commit

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._node_items: dict[str, _CommitNodeItem] = {}
        self._caption_font = mono_font(points=8)
        self._caption_metrics = QFontMetricsF(self._caption_font)
        self._nearby_refs: list[_OverviewRefGroup] = []
        self._ref_ys = []
        self._current_ref: _OverviewRefGroup | None = None
        self._overview_refs_key = None
        self._overview_ref_boxes = []
        self._overview_ref_text = {}
        self._overview_ref_pixmap = None
        self._overview_ref_pixmap_key = None
        self._edge_items: list[_GraphEdgeItem] = []
        self._edge_items_by_key = {}
        self._ref_items = {}
        self._focus_target: FocusTarget | None = None
        self._trace = FocusState()
        self._trace_index = TraceIndex()
        self._edge_picker = EdgePicker()
        self._trace_picker: EdgePicker | None = None
        self._pick_nodes = []
        self._pick_ys = []
        self._pressed_trace = None
        self._label_items: list[_RefLabelItem] = []
        self._content_rect = QRectF()
        self._graph_rect = QRectF()
        self._history_unavailable = False
        self._selected_hash: str | None = None
        self._highlighted_label: _RefLabelItem | None = None
        # Выбранная точка сравнения A: нужна только для доступности действия
        # «Сравнить с A» в контекстном меню. Само состояние ведёт MainWindow.
        self._compare_base_hash: str | None = None
        self._compare_badge = _CompareAnchorBadge(self.viewport())
        self._amend_head: str | None = None
        self._amend_enabled = False
        self._revert_disabled_reason = tr('Обновите состояние репозитория.')
        self.reset_block_reason = lambda: tr('Обновите состояние репозитория.')
        self.interactive_rebase_reason = lambda: self.reset_block_reason()
        self.bisect_reason = lambda: self.reset_block_reason()
        self._panning = False
        self._pan_start = QPoint()
        # Нажатие ЛКМ по пустому месту сначала считается возможным кликом:
        # выделение снимается только если мышь не сдвинулась. Иначе простое
        # перетаскивание графа сбрасывало бы выбранный коммит.
        self._pan_moved = False
        self._pending_empty_click = False

        # Уровни детализации. detail-элементы остаются в сцене верхнего уровня:
        # вложенность под общим корнем замедляет выборку элементов из индекса
        # сцены в разы, а переключение видимости происходит только при
        # пересечении порога масштаба. Обзорный режим рисует весь граф
        # несколькими примитивами (см. _GraphOverviewItem).
        self._overview_item: _GraphOverviewItem | None = None
        self._overview_active = False
        self._detail_visible = True
        # Данные обзорного режима накапливаются во время сборки сцены, чтобы не
        # проходить по всей истории вторым проходом после её завершения.
        self._overview_edges: dict[int, QPainterPath] = {}
        self._overview_nodes: dict[int, list[QPointF]] = {}
        self._overview_head: QPointF | None = None
        self._labels_visible = True

        # Слияние событий колеса: первое событие применяется сразу, остальные
        # копятся в пределах ZOOM_COALESCE_MS и применяются одним кадром.
        self._pending_zoom_factor = 1.0
        self._pending_zoom_anchor: QPoint | None = None
        self._zoom_timer = QTimer(self)
        self._zoom_timer.setSingleShot(True)
        self._zoom_timer.timeout.connect(self._flush_zoom)

        # Построение сцены. Пока идёт асинхронная сборка, set_graph уже вернул
        # управление, но часть узлов может отсутствовать: view_state/подсчёт
        # коммитов отражают только готовую часть, а select_commit запоминает
        # выбор до завершения.
        self._building = False
        self._build_nodes: tuple[GraphNode, ...] = ()
        self._build_nodes_by_hash: dict[str, GraphNode] = {}
        self._build_edges_by_child: dict[str, tuple[GraphEdge, ...]] = {}
        self._build_commits: dict[str, Commit] = {}
        self._build_labels: dict[str, tuple[_LabelSpec, ...]] = {}
        self._build_index = 0
        self._build_fit = False
        self._pending_view_state: GraphViewState | None = None
        self._pending_selection: tuple[str, bool] | None = None
        self._build_timer = QTimer(self)
        self._build_timer.setSingleShot(True)
        self._build_timer.timeout.connect(self._build_next_chunk)

        self.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        # Поправка области перерисовки под сглаживание не нужна: элементы
        # сглаживаются сами, а лишний запас только увеличивает область
        # перерисовки на каждом кадре.
        # DontSavePainterState здесь не используется: без восстановления
        # состояния между элементами кисть и перо одного элемента попадают в
        # следующий, и заливка подписи ref перекрашивается цветом узла.
        self.setOptimizationFlags(
            QGraphicsView.OptimizationFlag.DontAdjustForAntialiasing
        )
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        # Ползунки не нужны: граф двигается мышью, а от ухода из окна его
        # удерживает ограничение перетаскивания. Внутренние scroll-смещения
        # QGraphicsView при этом продолжают работать.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setBackgroundBrush(QBrush(QColor(colors()['canvas'])))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.viewport().setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
        self._scene.setSceneRect(QRectF(-220.0, -160.0, 440.0, 320.0))

        self.fit_graph_action = QAction(tr('Вписать граф'), self)
        self.fit_graph_action.setObjectName("fit_graph_action")
        self.fit_graph_action.setShortcut(QKeySequence("Ctrl+0"))
        self.fit_graph_action.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self.fit_graph_action.setStatusTip(tr('Вписать загруженную историю в окно'))
        self.fit_graph_action.setEnabled(False)
        self.fit_graph_action.triggered.connect(self.fit_graph)
        self.addAction(self.fit_graph_action)
        self.mini_map = GraphMap(self)
        self.tools = QFrame(self)
        self.tools.setObjectName("graph_tools")
        row = QHBoxLayout(self.tools)
        row.setContentsMargins(5, 3, 5, 3)
        row.setSpacing(2)
        self.percent = QLabel("100%", self.tools)
        for label, slot, tip in (("−", self.zoom_out, tr('Уменьшить')), ("+", self.zoom_in, tr('Увеличить')),
                                 (tr('Вписать граф'), self.fit_graph, tr('Вписать загруженную историю'))):
            button = QToolButton(self.tools)
            button.setText(label)
            button.setAccessibleName(tip)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            row.addWidget(button)
            if label == "−":
                row.addWidget(self.percent)
        self.tools.adjustSize()
        self.tools.raise_()
        self.mini_map.raise_()
        self.graph_ready.connect(self.mini_map.rebuild)
        self.horizontalScrollBar().valueChanged.connect(self.mini_map.scrolled)
        self.verticalScrollBar().valueChanged.connect(self.mini_map.scrolled)

    def refresh_appearance(self):
        self.setBackgroundBrush(QBrush(QColor(colors()["canvas"])))
        if self._overview_item is not None:
            self._overview_item.refresh_appearance()
        self.viewport().update()
        self._compare_badge.update()
        self.mini_map.update()

    def drawBackground(self, painter, rect):  # noqa: N802
        painter.fillRect(rect, QColor(colors()["canvas"]))
        painter.save()
        # Dots remain fine at every zoom; cost is bounded by the visible screen.
        transform = self.viewportTransform()
        origin = transform.map(QPointF(0,0))
        painter.resetTransform()
        area = transform.mapRect(rect).toAlignedRect().intersected(self.viewport().rect())
        key = colors()["grid"]
        if getattr(self,"_grid_key",None) != key:
            tile = QPixmap(14,14)
            tile.fill(Qt.GlobalColor.transparent)
            dots = QPainter(tile)
            dots.setPen(QColor(key))
            dots.drawPoint(0,0)
            dots.end()
            self._grid_tile, self._grid_key = tile, key
        offset = QPoint((area.left()-floor(origin.x()))%14, (area.top()-floor(origin.y()))%14)
        painter.drawTiledPixmap(area, self._grid_tile, offset)
        painter.restore()


    # --- публичный интерфейс ---

    def ref_lane_colors(self, heads: Iterable[str | None]) -> dict[str, str]:
        """Use exactly the scene's lane color for loaded or queued graph nodes."""
        result = {}
        for oid in set(heads) - {None}:
            item = self._node_items.get(oid)
            node = item.node if item is not None else self._build_nodes_by_hash.get(oid)
            if node is not None:
                result[oid] = self._lane_color(node.lane).name()
        return result

    def set_graph(
        self,
        layout: GraphLayout,
        *,
        commits: Sequence[Commit] = (),
        ref_labels: Mapping[str, Sequence[RefLabel]] | None = None,
        fit: bool = True,
        responsive_build: bool = False,
    ) -> None:
        """Показывает готовую раскладку.

        Для небольших графов сцена строится сразу. Для больших ``set_graph``
        только подготавливает данные и запускает сборку порциями: управление
        возвращается в event loop, а ``graph_ready`` испускается после того, как
        все узлы, рёбра и подписи добавлены. Так создание тысяч
        ``QGraphicsItem`` не блокирует окно.

        :param layout: узлы и рёбра, рассчитанные Application.
        :param commits: метаданные для подсказок (hash, автор, сообщение, дата).
        :param ref_labels: готовые метки ``BranchService.get_ref_labels``; если не
            переданы, подписи собираются из ``GraphNode.refs``. Для точного признака
            текущей ветки лучше передавать ``RefLabel``.
        :param fit: вписать историю в окно после загрузки.
        """
        focus_view = self.view_state() if self._focus_target is not None else None
        self._history_unavailable = False
        self._reset_scene()
        self._pending_view_state = focus_view
        if not layout.nodes:
            self._pending_view_state = None
            self._show_empty_state()
            self.graph_ready.emit()
            return

        nodes_by_hash = {node.commit_hash: node for node in layout.nodes}
        commits_by_hash = {commit.hash: commit for commit in commits}
        edges_by_child: dict[str, list[GraphEdge]] = {}
        for edge in layout.edges:
            if edge.child_hash in nodes_by_hash and edge.parent_hash in nodes_by_hash:
                edges_by_child.setdefault(edge.child_hash, []).append(edge)

        self._build_nodes = layout.nodes
        self._build_nodes_by_hash = nodes_by_hash
        self._build_edges_by_child = {
            child_hash: tuple(child_edges)
            for child_hash, child_edges in edges_by_child.items()
        }
        self._build_commits = commits_by_hash
        self._build_labels = self._display_labels(layout.nodes, ref_labels)
        self._build_index = 0
        self._build_fit = fit
        self._building = True

        # Keep the loader's animation responsive even for medium scenes that
        # would normally be cheap enough to build synchronously. Do not change
        # the established rendering path for refresh or a second already-open tab.
        self._active_build_budget = .004 if responsive_build else BUILD_CHUNK_BUDGET_SECONDS
        self._active_build_interval = 1 if responsive_build else 0
        threshold = 16 if responsive_build else ASYNC_BUILD_NODE_THRESHOLD
        if len(layout.nodes) <= threshold:
            self._consume_build_queue(budget=None)
            self._finish_build()
            return
        self._build_timer.start(self._active_build_interval)

    @property
    def is_building(self) -> bool:
        """Идёт ли сейчас постепенная сборка сцены."""
        return self._building

    def _consume_build_queue(self, *, budget: float | None) -> None:
        """Добавляет элементы сцены, пока не истёк бюджет времени.

        ``budget=None`` — построить всё сразу (маленький граф).
        """
        deadline = None if budget is None else perf_counter() + budget
        nodes = self._build_nodes
        while self._build_index < len(nodes):
            self._add_graph_node(nodes[self._build_index])
            self._build_index += 1
            if deadline is not None and perf_counter() >= deadline:
                break

    def _build_next_chunk(self) -> None:
        if not self._building:
            return
        self._consume_build_queue(budget=self._active_build_budget)
        if self._build_index < len(self._build_nodes):
            self._build_timer.start(self._active_build_interval)
        else:
            self._finish_build()

    def _add_graph_node(self, node: GraphNode) -> None:
        """Добавляет рёбра коммита, его узел и подписи ref."""
        child_edges = self._build_edges_by_child.get(node.commit_hash, ())
        for index, edge in enumerate(child_edges):
            parent = self._build_nodes_by_hash[edge.parent_hash]
            lane_color = self._lane_color(parent.lane)
            edge_item = _GraphEdgeItem(edge, lane_color, dashed=index > 0, focus=self._trace)
            self._scene.addItem(edge_item)
            self._edge_items.append(edge_item)
            self._edge_items_by_key[edge_item.key] = edge_item
            self._edge_picker.add(edge)
            self._add_overview_edge(edge, parent.lane)

        labels = self._build_labels.get(node.commit_hash, ())
        commit = self._build_commits.get(node.commit_hash)
        self._trace_index.add(node.commit_hash, child_edges, (
            label.full_name for label in labels if self._is_branch_ref(label.full_name)))
        self._pick_nodes.append(node)
        is_merge = bool(commit is not None and commit.is_merge) or len(child_edges) > 1
        is_head = "HEAD" in node.refs or any(label.is_current for label in labels)
        item = _CommitNodeItem(
            node,
            self._lane_color(node.lane),
            is_merge=is_merge,
            is_head=is_head,
            is_compare_base=node.commit_hash == self._compare_base_hash,
            commit=commit,
            tooltip=self._tooltip(node, commit),
            focus=self._trace,
        )
        item.setPos(node.x, node.y)
        self._scene.addItem(item)
        item.set_caption(commit.subject if commit else "", bool(labels), self._caption_font, self._caption_metrics)
        self._node_items[node.commit_hash] = item
        self._graph_rect = self._graph_rect.united(item.sceneBoundingRect())
        self._add_overview_node(node)
        if is_head:
            self._overview_head = QPointF(node.x, node.y)
        if labels:
            ordered = tuple(sorted(labels, key=lambda label: not label.is_current))
            entry = _OverviewRefGroup(node.y, node.x, node.commit_hash, ordered,
                                      self._lane_color(node.lane).lighter(168))
            self._nearby_refs.append(entry)
            if ordered[0].is_current:
                self._current_ref = entry
        self._add_ref_labels(item, labels, self._lane_color(node.lane))

    def _add_overview_edge(self, edge: GraphEdge, lane: int) -> None:
        """Копит рёбра обзорного режима одним путём на цвет дорожки."""
        key = lane % len(_LANE_COLORS)
        path = self._overview_edges.get(key)
        if path is None:
            path = QPainterPath()
            self._overview_edges[key] = path
        first_x, first_y = edge.points[0]
        path.moveTo(first_x, first_y)
        _trace_edge(path, edge)

    def _add_overview_node(self, node: GraphNode) -> None:
        """Копит центры узлов обзорного режима по цветам дорожек."""
        self._overview_nodes.setdefault(node.lane % len(_LANE_COLORS), []).append(
            QPointF(node.x, node.y)
        )

    def _build_overview_item(self) -> None:
        """Создаёт обзорный элемент по накопленным во время сборки данным."""
        if self._overview_item is not None:
            if self._overview_item.scene() is self._scene:
                self._scene.removeItem(self._overview_item)
            self._overview_item = None
        if not self._overview_edges and not self._overview_nodes:
            return
        edges = [
            (self._lane_color(key), path)
            for key, path in sorted(self._overview_edges.items())
        ]
        nodes = [
            (self._lane_color(key), QPolygonF(points))
            for key, points in sorted(self._overview_nodes.items())
        ]
        item = _GraphOverviewItem(
            self._content_rect,
            edges,
            nodes,
            head_position=self._overview_head,
        )
        # В сцену элемент попадает только в обзорном режиме: в обычном он бы
        # напрасно участвовал в обходе сцены на каждом кадре.
        item.setVisible(False)
        item.sync(self.zoom_factor, self._selected_position(), self._selected_lane_color())
        self._overview_item = item

    def _finish_build(self) -> None:
        """Завершает сборку: считает границы, вписывает граф и сообщает готовность."""
        self._build_timer.stop()
        self._building = False
        self._nearby_refs.sort(key=lambda item: item.y)
        self._ref_ys = [item.y for item in self._nearby_refs]
        self._pick_nodes.sort(key=lambda node:node.y)
        self._pick_ys = [node.y for node in self._pick_nodes]
        self._edge_picker.finish()
        self._trace_index.finish()
        self._apply_trace()
        self._content_rect = self._scene.itemsBoundingRect()
        self.fit_graph_action.setEnabled(True)

        pending_view = self._pending_view_state
        self._pending_view_state = None
        if pending_view is not None:
            # Положение, запрошенное во время сборки (например, после refresh),
            # важнее автоматической подгонки.
            self.restore_view_state(pending_view)
        elif self._build_fit:
            self.fit_graph()
            if self.zoom_factor < 0.72:
                # The initial view is readable. Fitting the entire history is an explicit action.
                self.setTransform(QTransform().scale(1,1))
                self._update_scene_rect()
                first = next(iter(self._node_items.values()))
                self.centerOn(first.scenePos()+QPointF(0,self.viewport().height()*.35))
                self._apply_level_of_detail()
        else:
            self._update_scene_rect()
            self.viewport().update()

        pending_selection = self._pending_selection
        self._pending_selection = None
        if pending_selection is not None and self._selected_hash is None:
            commit_hash, emit_signal = pending_selection
            self.select_commit(commit_hash, emit_signal=emit_signal)

        self._build_nodes = ()
        self._build_nodes_by_hash = {}
        self._build_edges_by_child = {}
        self._build_commits = {}
        self._build_labels = {}
        self._build_index = 0
        self._build_fit = False
        self._build_overview_item()
        self._apply_level_of_detail()
        self.graph_ready.emit()

    def clear(self) -> None:
        """Очищает сцену и показывает пустое состояние."""
        self._history_unavailable = False
        self._focus_target = None
        self._compare_base_hash = None
        self._amend_head = None
        self._amend_enabled = False
        self._revert_disabled_reason = tr('Обновите состояние репозитория.')
        self._reset_scene()
        self._show_empty_state()
        self.mini_map.rebuild()

    def show_history_unavailable(self) -> None:
        self._history_unavailable = True
        self.viewport().update()

    def fit_graph(self) -> None:
        """Вписывает загруженную историю в окно с сохранением пропорций."""
        if self._building:
            # Во время порционной сборки граф ещё неполный: откладываем Fit до
            # завершения, иначе он впишет только уже созданную часть.
            self._build_fit = True
            self._pending_view_state = None
            return
        if not self._node_items:
            self.resetTransform()
            self.centerOn(0.0, 0.0)
            self.viewport().update()
            return

        content = self._content_rect
        if content.isEmpty():
            return
        padded = content.adjusted(-FIT_MARGIN, -FIT_MARGIN, FIT_MARGIN, FIT_MARGIN)
        viewport = self.viewport().rect()
        if viewport.width() <= 1 or viewport.height() <= 1:
            return

        scale = min(viewport.width() / padded.width(), viewport.height() / padded.height())
        scale = max(MIN_ZOOM, min(MAX_ZOOM, scale))
        self.setTransform(QTransform().scale(scale, scale))
        self._update_scene_rect()
        self.centerOn(padded.center())
        self._apply_level_of_detail()

    def zoom_in(self) -> None:
        self._zoom_by(ZOOM_STEP)

    def zoom_out(self) -> None:
        self._zoom_by(1.0 / ZOOM_STEP)

    def view_state(self) -> GraphViewState | None:
        """Сохраняемое положение графа: масштаб и центр окна.

        ``None`` — граф не загружен, запоминать нечего. Центр берётся в
        координатах сцены, поэтому состояние не зависит от размера окна.
        Во время порционной сборки возвращается ``None``: частичное положение
        не должно попадать в настройки.
        """
        if self._building or not self._node_items:
            return None
        center = self.mapToScene(self.viewport().rect().center())
        return GraphViewState(
            zoom=self.zoom_factor,
            center_x=center.x(),
            center_y=center.y(),
        )

    def capture_camera(self):
        """Temporary per-tab camera; preserve subpixel scroll/transform exactly."""
        state = self.view_state()
        if state is None:
            return None
        return (state, self.viewport().size(), self.transform(),
                self.horizontalScrollBar().value(), self.verticalScrollBar().value())

    def restore_camera(self, camera):
        state, size, transform, left, top = camera
        if not self._node_items or self._building:
            return self.restore_view_state(state)
        if self.viewport().size() == size:
            self.setTransform(transform)
            self._update_scene_rect()
            self.horizontalScrollBar().setValue(left)
            self.verticalScrollBar().setValue(top)
        else:
            self.setTransform(QTransform().scale(state.zoom, state.zoom))
            self._update_scene_rect()
            self.centerOn(state.center_x, state.center_y)
            current = self.mapToScene(self.viewport().rect().center())
            self.translate(current.x() - state.center_x, current.y() - state.center_y)
        self._apply_level_of_detail()
        self.viewport().update()
        return True

    def restore_view_state(self, state: GraphViewState) -> bool:
        """Восстанавливает масштаб и центр окна из прошлого запуска.

        Если в сохранённом состоянии нет центра (настройки прежней версии
        хранили только масштаб), применяется масштаб вокруг центра вписанного
        графа: точного положения там нет. Иначе положение могло быть получено
        на другом графе (другой репозиторий) или при другом размере окна,
        поэтому после установки оно ограничивается теми же пределами, что и
        перетаскивание мышью: граф не уходит из окна. ``False`` — граф не загружен
        (в том числе если порционная сборка ещё не завершена: положение будет
        применено автоматически после её окончания).
        """
        if self._building:
            self._pending_view_state = state
            return False
        if not self._node_items:
            return False
        zoom = max(MIN_ZOOM, min(MAX_ZOOM, float(state.zoom)))
        if state.center_x is None or state.center_y is None:
            current = self.zoom_factor
            if current > 0:
                self._zoom_by(zoom / current)
            return True
        self.setTransform(QTransform().scale(zoom, zoom))
        self._update_scene_rect()
        self.centerOn(state.center_x, state.center_y)
        # centerOn двигает полосы прокрутки целыми пикселями и теряет доли
        # координаты сцены. Доводим центр субпиксельным translate, как при зуме
        # колесом, чтобы позиция восстанавливалась точнее.
        anchor = self.viewport().rect().center()
        current = self.mapToScene(anchor)
        self.translate(
            current.x() - state.center_x, current.y() - state.center_y
        )
        # Положение с другого графа не должно уводить узлы из окна.
        self._apply_origin(self.mapToScene(QPoint(0, 0)), strict=True)
        self._apply_level_of_detail()
        self.viewport().update()
        return True

    def select_commit(self, commit_hash: str, *, emit_signal: bool = False) -> bool:
        """Выбирает узел по hash; возвращает ``False``, если такого узла нет.

        Если сцена ещё строится порциями, выбор запоминается и применяется после
        появления узла. Это нужно при refresh/догрузке большой истории, когда
        ``WorkspacePage`` восстанавливает выбранный коммит сразу после
        ``set_graph``.
        """
        item = self._node_items.get(commit_hash)
        if item is None:
            if self._building:
                self._pending_selection = (commit_hash, emit_signal)
            return False
        self._select_commit(item, emit=emit_signal)
        return True

    def center_on_commit(
        self, commit_hash: str, *, ensure_visible: bool = False
    ) -> bool:
        """Ставит узел в центр видимой области; по умолчанию не меняя масштаб.

        Используется переходом к тегу и переходом из результатов поиска.
        Субпиксельный сдвиг после ``centerOn`` нужен потому, что полосы прокрутки
        округляют координаты до пикселя.

        ``ensure_visible=True`` дополнительно увеличивает масштаб до
        ``REVEAL_MIN_ZOOM``, если граф сильно отдалён: иначе найденный коммит
        остаётся точкой в несколько пикселей и его не видно. При обычном
        масштабе (не меньше порога) он не меняется.
        """
        item = self._node_items.get(commit_hash)
        if item is None:
            return False
        if ensure_visible:
            self._ensure_readable_zoom()
        point = item.scenePos()
        self.centerOn(point)
        anchor = self.viewport().rect().center()
        current = self.mapToScene(anchor)
        self.translate(current.x() - point.x(), current.y() - point.y())
        self.viewport().update()
        return True

    def reveal_tag(self, commit_hash: str, full_ref: str) -> bool:
        """Показывает коммит тега в центре и выделяет его метку.

        Масштаб не сбрасывается. Единственное исключение — слишком сильное
        отдаление, при котором подписи ref не рисуются: тогда масштаб
        увеличивается до читаемого, иначе выделенную метку нельзя увидеть.
        ``False`` — коммита нет в загруженном графе (например, история ещё
        догружается).
        """
        if not self.center_on_commit(commit_hash, ensure_visible=True):
            return False
        self._ensure_labels_visible()
        self.highlight_tag(full_ref)
        return True

    def highlight_tag(self, full_ref: str) -> bool:
        """Выделяет метку конкретного тега по полному ref.

        На одном коммите может быть несколько тегов, поэтому сравнивается
        ``refs/tags/<name>``, а не отображаемое имя.
        """
        item = next(
            (
                label_item
                for label_item in self._label_items
                if label_item.label.is_tag
                and label_item.label.full_name == full_ref
            ),
            None,
        )
        if item is None:
            return False
        if self._highlighted_label is item:
            return True
        if self._highlighted_label is not None:
            self._highlighted_label.set_highlighted(False)
        self._highlighted_label = item
        item.set_highlighted(True)
        return True

    @property
    def highlighted_tag_ref(self) -> str | None:
        """Полный ref выделенной метки тега либо ``None``."""
        label = self._highlighted_label
        return None if label is None else label.label.full_name

    def set_compare_base(self, commit_hash: str | None) -> None:
        """Запоминает точку A, помечает её узел и обновляет контекстное меню.

        Метка A — отдельный экранный значок у реального узла, не заменяющий
        обычный выбор коммита. Метка сохраняется при перестройке графа (refresh и догрузка
        истории), пока её не сбросят через ``None``. Граф не хранит результатов
        сравнения и не запускает Git: значение нужно ещё и для доступности
        действия «Сравнить с A» на другом узле (ТЗ §39.3).
        """
        old = self._node_items.get(self._compare_base_hash)
        self._compare_base_hash = commit_hash
        node = self._node_items.get(commit_hash)
        if old is not None and old is not node:
            old.set_compare_base(False)
        if node is not None:
            node.set_compare_base(True)
        self._position_compare_badge()
        self._overview_refs_key = None
        self._overview_ref_pixmap_key = None
        self.viewport().update()

    @property
    def compare_base_hash(self) -> str | None:
        """Hash точки A или ``None``, если точка не выбрана."""
        return self._compare_base_hash

    def set_amend_head(self, head_hash: str | None) -> None:
        self._amend_head = head_hash

    def set_amend_enabled(self, enabled: bool) -> None:
        self._amend_enabled = enabled

    def set_revert_disabled_reason(self, reason: str) -> None:
        self._revert_disabled_reason = reason

    def build_commit_menu(self, commit_hash: str) -> QMenu:
        """Создаёт контекстные действия для узла коммита."""
        menu = ActionMenu(self)
        menu.setToolTipsVisible(True)
        choose_action = menu.command(tr('Выбрать как A'), glyph="base")
        choose_action.setObjectName("graph_choose_compare_base")
        choose_action.triggered.connect(
            lambda _checked=False, h=commit_hash: self.compare_base_requested.emit(h)
        )

        compare_action = menu.command(tr('Сравнить с A'), glyph="compare")
        compare_action.setObjectName("graph_compare_with_base")
        compare_action.setEnabled(
            self._compare_base_hash is not None
            and self._compare_base_hash != commit_hash
        )
        if self._compare_base_hash is None:
            compare_action.setToolTip(tr('Сначала выберите точку A на другом коммите.'))
        elif self._compare_base_hash == commit_hash:
            compare_action.setToolTip(
                tr('Это выбранная точка A: сравнение с собой запрещено.')
            )
        compare_action.triggered.connect(
            lambda _checked=False, h=commit_hash: self.compare_with_base_requested.emit(h)
        )
        item = self._node_items.get(commit_hash)
        commit = item.commit if item is not None else None
        if commit is not None or commit_hash == self._amend_head:
            menu.addSeparator()
        if commit_hash == self._amend_head:
            amend_action = menu.command(tr('Изменить последний коммит (Amend)'), glyph="edit", danger=True)
            amend_action.setObjectName("graph_amend_commit")
            amend_action.setEnabled(self._amend_enabled)
            amend_action.triggered.connect(
                lambda _checked=False, h=commit_hash: self.amend_requested.emit(h)
            )
        if commit is not None:
            tree = menu.command(tr('Дерево коммита…'), glyph="tree")
            tree.setObjectName("graph_repository_tree")
            tree.triggered.connect(lambda _checked=False, h=commit.hash: self.tree_requested.emit(h))
            menu.addSeparator()
            reset = menu.command(tr('Сбросить текущую ветку сюда…'), glyph="reset", danger=True)
            reset.setObjectName("graph_reset_commit")
            reason = self.reset_block_reason()
            reset.setEnabled(not reason)
            reset.setToolTip(reason)
            reset.triggered.connect(lambda: self.reset_requested.emit(commit.hash))
            interactive = menu.command(tr('Интерактивно переписать коммиты после этого…'), glyph="rebase", danger=True)
            interactive.setObjectName("graph_interactive_rebase")
            interactive_reason = self.interactive_rebase_reason()
            interactive.setEnabled(not interactive_reason)
            interactive.setToolTip(interactive_reason)
            interactive.triggered.connect(lambda: self.interactive_rebase_requested.emit(commit.hash))
            bisect = menu.command(tr('Поиск проблемного коммита (Bisect)…'), glyph="bisect")
            bisect.setObjectName("graph_bisect")
            bisect_reason = self.bisect_reason()
            bisect.setEnabled(not bisect_reason)
            bisect.setToolTip(bisect_reason)
            bisect.triggered.connect(lambda: self.bisect_requested.emit(commit.hash))
            action = menu.command(tr('Отменить коммит (Revert)'), glyph="apply")
            action.setObjectName("graph_revert_commit")
            reason = self._revert_disabled_reason
            if commit.is_root:
                reason = user_message(RevertUnavailableError("root_commit"))
            elif commit.is_merge:
                reason = user_message(RevertUnavailableError("merge_commit"))
            action.setEnabled(not reason)
            if reason:
                action.setToolTip(reason)
            action.triggered.connect(
                lambda _checked=False: self.revert_requested.emit(commit)
            )
            if len(commit.parent_hashes) == 1:
                self._add_cherry_pick_action(menu, commit)
        return menu

    def _add_cherry_pick_action(self, menu: QMenu, commit: Commit) -> None:
        action = menu.command(tr('Применить коммит к текущей ветке (Cherry-pick)'), glyph="merge")
        action.setObjectName("graph_cherry_pick_commit")
        action.setEnabled(False)
        action.setToolTip(tr('Проверяется доступность Cherry-pick…'))
        action.triggered.connect(
            lambda _checked=False: self.cherry_pick_requested.emit(commit)
        )

        def checked(error: BaseException | None) -> None:
            if not isValid(action):
                return
            if (
                isinstance(error, CherryPickUnavailableError)
                and error.reason == "already_ancestor"
            ):
                action.setVisible(False)
                return
            action.setEnabled(error is None)
            action.setToolTip(user_message(error) if error is not None else "")

        menu.aboutToShow.connect(
            lambda: self.cherry_pick_availability_requested.emit(commit.hash, checked)
        )

    def _ensure_labels_visible(self) -> None:
        """Доводит масштаб до читаемого, если подписи скрыты сильным отдалением."""
        if self._labels_visible or not self._label_items:
            return
        zoom = self.zoom_factor
        if zoom >= LABEL_MIN_ZOOM:
            return
        self._zoom_by(LABEL_MIN_ZOOM * 1.01 / zoom)

    def _ensure_readable_zoom(self) -> None:
        """Увеличивает масштаб до читаемого, если граф сильно отдалён.

        Нужен переходам «Показать на графе»: при масштабе ниже
        ``REVEAL_MIN_ZOOM`` узел коммита занимает несколько пикселей, и найти его
        глазами нельзя. Уже достаточный масштаб не меняется.
        """
        zoom = self.zoom_factor
        if zoom <= 0 or zoom >= REVEAL_MIN_ZOOM:
            return
        self._zoom_by(REVEAL_MIN_ZOOM * 1.01 / zoom)

    @property
    def selected_commit_hash(self) -> str | None:
        return self._selected_hash

    @property
    def zoom_factor(self) -> float:
        return float(self.transform().m11())

    @property
    def commit_count(self) -> int:
        return len(self._node_items)

    @property
    def edge_count(self) -> int:
        return len(self._edge_items)

    @property
    def is_empty(self) -> bool:
        return not self._node_items

    # --- события ---

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt API)
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        step = ZOOM_STEP if delta > 0 else 1.0 / ZOOM_STEP
        self._pending_zoom_factor *= step
        self._pending_zoom_anchor = event.position().toPoint()
        if not self._zoom_timer.isActive():
            # Одиночный щелчок колеса не должен ждать таймера: первое событие
            # применяется сразу, а следующие в пределах окна копятся в него.
            self._flush_zoom(start_window=True)
        event.accept()

    def _flush_zoom(self, *, start_window: bool = False) -> None:
        """Применяет накопленный за окно слияния шаг масштабирования."""
        factor = self._pending_zoom_factor
        anchor = self._pending_zoom_anchor
        self._pending_zoom_factor = 1.0
        self._zoom_timer.stop()
        if abs(factor - 1.0) > 1e-9:
            self._zoom_by(factor, anchor=anchor)
        if start_window and self._node_items:
            self._zoom_timer.start(ZOOM_COALESCE_MS)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.button() == Qt.MouseButton.LeftButton:
            position = event.position().toPoint()
            self._pressed_tag = None
            self._pressed_trace = None
            self._pending_empty_click = False
            self._pan_moved = False
            ref = self._ref_at(position)
            if ref is not None and ref[0].is_tag:
                self._pressed_tag = self._ref_items.get(ref[0].full_name)
            elif ref is not None and self._is_branch_ref(ref[0].full_name):
                self._pressed_trace = FocusTarget(ref=ref[0].full_name)
            elif ref is not None:
                # Detached HEAD remains a commit target.
                item = self._node_items.get(ref[1])
                if item is not None:
                    self._select_commit(item, emit=True)
            else:
                # Actual nodes win over traces. In overview the legacy large
                # pick tolerance is a fallback: a visible line between small
                # nodes must remain an independently clickable target.
                item = (self._overview_node_at(position, radius=max(1.,NODE_RADIUS*self.zoom_factor+.7))
                        if self._overview_active else self._commit_item_at(position))
                edge = None
                if item is None and not self._building:
                    edge = self._pick_branch_edge(position)
                if item is None and edge is None and self._overview_active:
                    item = self._overview_node_at(position)
                if item is not None:
                    self._select_commit(item, emit=True)
                elif edge is not None:
                    self._pressed_trace = FocusTarget(edge=edge)
                else:
                    self._pending_empty_click = True
            self._start_pan(event)
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pressed_tag = None
            self._pressed_trace = None
            self._pending_empty_click = False
            self._pan_moved = False
            self._start_pan(event)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if self._panning:
            current = event.position().toPoint()
            delta = current - self._pan_start
            if delta.manhattanLength():
                self._pan_moved = True
            self._scroll_by(delta.x(), delta.y())
            self._pan_start = current
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if self._panning and event.button() in (
            Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton,
        ):
            clicked = not self._pan_moved and event.button() == Qt.MouseButton.LeftButton
            empty_click = self._pending_empty_click and clicked
            tag, trace = self._pressed_tag, self._pressed_trace
            self._panning = False
            self._pending_empty_click = False
            self._pan_moved = False
            self._pressed_tag = None
            self._pressed_trace = None
            self.viewport().setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
            if clicked and tag is not None and isValid(tag):
                self._select_tag_label(tag)
            elif clicked and trace is not None:
                self._toggle_trace(trace)
            elif empty_click:
                if self._focus_target is not None:
                    self.clear_branch_focus()
                else:
                    self._clear_selection()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 (Qt API)
        if event.key() == Qt.Key.Key_Escape and self._focus_target is not None:
            self.clear_branch_focus()
            event.accept()
            return
        super().keyPressEvent(event)

    def build_background_menu(self) -> QMenu:
        menu = ActionMenu(self)
        menu.command(tr('Журнал HEAD'), self.reflog_requested.emit, glyph="journal")
        return menu

    def contextMenuEvent(self, event) -> None:  # noqa: N802 (Qt API)
        """Контекстное меню узла коммита."""
        ref = self._ref_at(event.pos())
        if ref is not None and ref[0].full_name.startswith(("refs/heads/", "refs/remotes/", "refs/tags/")):
            self.ref_menu_requested.emit(ref[0].full_name, event.globalPos())
            event.accept()
            return
        item = self._node_at(event.pos())
        menu = self.build_background_menu() if item is None else self.build_commit_menu(item.commit_hash)
        menu.exec(event.globalPos())
        menu.deleteLater()
        event.accept()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if hasattr(self, "mini_map"):
            self._position_graph_controls()
        if not self._node_items:
            super().resizeEvent(event)
            self._update_scene_rect()
            return
        old_size = event.oldSize()
        center: QPointF | None = None
        if old_size.width() > 0 and old_size.height() > 0:
            center = self.mapToScene(
                QPoint(old_size.width() // 2, old_size.height() // 2)
            )
        super().resizeEvent(event)
        self._update_scene_rect()
        if center is not None:
            self.centerOn(center)
        self._clamp_view()
        self._apply_level_of_detail()

    def _position_graph_controls(self):
        r = self.viewport().geometry()
        self.tools.move(r.left()+10,max(2,r.bottom()-self.tools.height()-9))
        self.mini_map.move(max(2,r.right()-self.mini_map.width()-9),max(2,r.bottom()-self.mini_map.height()-9))
        self.mini_map.setVisible(self.mini_map.cached is not None and r.width()>=350 and r.height()>=185)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().paintEvent(event)
        self._position_compare_badge()
        if hasattr(self, "mini_map"):
            self._position_graph_controls()
            percent = f"{self.zoom_factor:.0%}"
            if self.percent.text() != percent:
                self.percent.setText(percent)
                self.tools.adjustSize()
            self.mini_map.update()
        if self._node_items:
            if self.zoom_factor < LABEL_MIN_ZOOM and not self._building:
                self._draw_overview_refs()
            return
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        font = QFont(self.font())
        font.setPointSizeF(11.0)
        painter.setFont(font)
        painter.setPen(QColor("#64748b"))
        painter.drawText(
            self.viewport().rect(),
            int(Qt.AlignmentFlag.AlignCenter),
            tr('Не удалось загрузить историю. Обновите репозиторий.') if self._history_unavailable else tr(EMPTY_STATE_TEXT),
        )
        painter.end()

    def _compare_badge_geometry(self):
        node = self._node_items.get(self._compare_base_hash)
        if node is None:
            return None
        view = self.viewport().rect()
        pos = self.mapFromScene(node.scenePos())
        if not view.contains(pos):
            return None
        radius = (OVERVIEW_MARKER_RADIUS_PX if self._overview_active else
                  max(3.0,(node._radius+2.5)*self.zoom_factor))
        size, leader = COMPARE_BADGE_SIZE, COMPARE_BADGE_LEADER
        distance = ceil(radius)+2
        # Always prefer the left side, away from detail captions/refs.
        left = QRect(pos.x()-distance-size-leader,pos.y()-size//2,size+leader,size)
        if view.contains(left):
            return left,"left",size//2
        # At a viewport edge use the nearest vertical side, not a badge over
        # the node or an unrelated commit caption. The tail follows its x.
        x = max(view.left(),min(pos.x()-size//2,view.right()-size+1))
        above = QRect(x,pos.y()-distance-size-leader,size,size+leader)
        if view.contains(above):
            return above,"above",pos.x()-x
        below = QRect(x,pos.y()+distance,size,size+leader)
        if view.contains(below):
            return below,"below",pos.x()-x
        return None

    def _position_compare_badge(self):
        if not hasattr(self,"_compare_badge"):
            return
        placement = self._compare_badge_geometry()
        if placement is None:
            self._compare_badge.hide()
            return
        rect, side, offset = placement
        self._compare_badge.place(rect,side,offset)

    def _layout_overview_refs(self, metrics, font_key):
        """Pack only viewport refs, at their real node rows, into screen-space lanes.

        A y-sorted index gives both viewport bounds in logarithmic time. The
        occupancy index is local to a screen-height band, so a dense cluster
        near the top cannot exhaust an unrelated row's label budget. Cache
        unchanged camera layouts and text measurements; do not visit commits
        without refs or build any extra graphics items.
        """
        viewport = self.viewport()
        width, height = viewport.width(), viewport.height()
        transform = self.viewportTransform()
        sx, sy = transform.m11(), transform.m22()
        dx, dy = transform.dx(), transform.dy()
        key = (width, height, sx, sy, dx, dy, font_key,self._compare_base_hash)
        if key == self._overview_refs_key:
            return self._overview_ref_boxes
        self._overview_refs_key = key
        boxes = []
        self._overview_ref_boxes = boxes
        if not self._ref_ys or sx <= 0 or sy <= 0:
            return boxes

        first = bisect_left(self._ref_ys, -dy / sy)
        last = bisect_right(self._ref_ys, (height - dy) / sy)
        # Each reserved rectangle has only a few 22px bands. Screen buckets
        # keep intersection work independent of the number of earlier rows.
        band_height = 22
        occupied = {}
        blocked_anchors = set()

        def room(x, top, bottom):
            left, right = x - 6, x + 6
            left_limit, right_limit = 0, width
            for band in range(floor(top / band_height), floor(bottom / band_height) + 1):
                for l, t, r, b in occupied.get(band, ()):
                    if b <= top or t >= bottom:
                        continue
                    if l < left and r > left_limit:
                        left_limit = min(left, r)
                    if r > right and l < right_limit:
                        right_limit = max(right, l)
            return left, right, left_limit, right_limit

        def reserve(box):
            l, t, r, b = box.left()-4, box.top()-2, box.right()+4, box.bottom()+2
            for band in range(floor(t / band_height), floor(b / band_height) + 1):
                occupied.setdefault(band, []).append((l, t, r, b))

        marker = self._compare_badge_geometry()
        if marker is not None:
            reserve(QRectF(marker[0]))

        def pack(group):
            # Zoom is uniform and translation-only; integer pixel coordinates
            # match mapFromScene without allocating a QPoint for every ref.
            x, y = round(group.x*sx + dx), round(group.y*sy + dy)
            if not (0 <= x < width and 9 <= y <= height-9):
                return
            anchor = (x, y)
            if anchor in blocked_anchors:
                return
            top, bottom = y-9, y+9
            left, right, left_limit, right_limit = room(x, top, bottom)
            # Multiple actual refs at one node can share its row, to either
            # side, provided the available space permits readable labels.
            for label in group.labels:
                left_room, right_room = left-left_limit, right_limit-right
                if max(left_room, right_room) < 16:
                    blocked_anchors.add(anchor)
                    break
                cache_key = (font_key, label.text)
                measured = self._overview_ref_text.get(cache_key)
                if measured is None:
                    title = metrics.elidedText(label.text, Qt.TextElideMode.ElideRight, 100)
                    measured = (title, metrics.horizontalAdvance(title)+10)
                    self._overview_ref_text[cache_key] = measured
                title, w = measured
                if w <= right_room:
                    use_right = True
                elif w <= left_room:
                    use_right = False
                else:
                    # An edge of the viewport or a nearby lane may permit a
                    # shorter but still useful label. Never overlap or move y.
                    use_right = right_room >= left_room
                    available = right_room if use_right else left_room
                    if available < 46:
                        continue
                    title = metrics.elidedText(label.text, Qt.TextElideMode.ElideRight, int(available-10))
                    w = metrics.horizontalAdvance(title)+10
                    if w > available:
                        continue
                if use_right:
                    box = QRectF(right, top, w, 18)
                    right += w+4
                else:
                    box = QRectF(left-w, top, w, 18)
                    left -= w+4
                boxes.append((group, label, title, box))
                reserve(box)

        # The current ref keeps priority at its actual position, rather than
        # promoting it to an artificial position at the top of the viewport.
        current = self._current_ref
        if current is not None:
            pack(current)
        for i in range(first, last):
            group = self._nearby_refs[i]
            if group is not current:
                pack(group)
        return boxes

    def _draw_overview_refs(self):
        """Draw readable refs at screen-pixel size throughout the visible graph."""
        if not self._ref_ys:
            return
        painter = QPainter(self.viewport())
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            font = self.font()
            font.setPointSizeF(LABEL_FONT_SIZE)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            font_key = (font.key(), metrics.height(), self.logicalDpiX(), self.logicalDpiY())
            boxes = self._layout_overview_refs(metrics, font_key)
            if not boxes:
                self._overview_ref_pixmap = None
                self._overview_ref_pixmap_key = None
                return
            # Repeated paints of an unchanged view are a single blit, even
            # when the screen holds many labels. Allocate only their bounds.
            dpr = self.viewport().devicePixelRatioF()
            key = (self._overview_refs_key, dpr, self._trace.revision)
            if key != self._overview_ref_pixmap_key:
                self._overview_ref_pixmap_key = key
                self._overview_ref_pixmap = None
                bounds = QRectF(boxes[0][3])
                for _, _, _, box in boxes[1:]:
                    bounds = bounds.united(box)
                bounds = bounds.adjusted(-1, -1, 1, 1).toAlignedRect()
                pixmap = QPixmap(ceil(bounds.width()*dpr), ceil(bounds.height()*dpr))
                pixmap.setDevicePixelRatio(dpr)
                pixmap.fill(Qt.GlobalColor.transparent)
                if (pixmap.isNull() or pixmap.logicalDpiX() != self.logicalDpiX()
                        or pixmap.logicalDpiY() != self.logicalDpiY()):
                    # On another DPI screen the actual viewport metrics win.
                    self._paint_overview_ref_boxes(painter, boxes)
                    return
                cache_painter = QPainter(pixmap)
                try:
                    cache_painter.setFont(font)
                    cache_painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    cache_painter.translate(-bounds.left(), -bounds.top())
                    self._paint_overview_ref_boxes(cache_painter, boxes)
                finally:
                    cache_painter.end()
                self._overview_ref_pixmap = (bounds.topLeft(), pixmap)
            if self._overview_ref_pixmap is None:
                self._paint_overview_ref_boxes(painter, boxes)
                return
            origin, pixmap = self._overview_ref_pixmap
            painter.drawPixmap(origin, pixmap)
        finally:
            painter.end()

    def _paint_overview_ref_boxes(self, painter, boxes):
        for group, label, title, box in boxes:
            dim = self._trace.active and group.commit_hash not in self._trace.nodes
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_dim_ref_color(group.fill) if dim else group.fill)
            painter.drawRoundedRect(box, 4, 4)
            painter.setPen(QColor(colors()["muted"]) if dim else QColor("#161529"))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, title)

    def scrollContentsBy(self, dx, dy):  # noqa: N802 (Qt API)
        super().scrollContentsBy(dx, dy)
        self._position_compare_badge()
        if (getattr(self, "_ref_ys", None) and not self._building
                and self.zoom_factor < LABEL_MIN_ZOOM):
            # The screen-size overlay is repacked on pan. Invalidate the
            # previous screen labels rather than leaving pixels from blitting.
            self.viewport().update()

    # --- внутренняя реализация ---

    def _reset_scene(self) -> None:
        # Незавершённая порционная сборка больше не должна добавлять элементы
        # в новую сцену. Таймер принадлежит виджету, поэтому его достаточно
        # остановить; проверка _building отбросит уже поставленный в очередь тик.
        self._build_timer.stop()
        self._zoom_timer.stop()
        self._pending_zoom_factor = 1.0
        self._pending_zoom_anchor = None
        self._building = False
        self._build_nodes = ()
        self._build_nodes_by_hash = {}
        self._build_edges_by_child = {}
        self._build_commits = {}
        self._build_labels = {}
        self._build_index = 0
        self._build_fit = False
        self._pending_view_state = None
        self._pending_selection = None
        self._nearby_refs.clear()
        self._ref_ys.clear()
        self._current_ref = None
        self._overview_refs_key = None
        self._overview_ref_boxes = []
        self._overview_ref_text.clear()
        self._overview_ref_pixmap = None
        self._overview_ref_pixmap_key = None
        self._pressed_tag = None
        self._pressed_trace = None
        self._trace.replace()
        self._trace_index = TraceIndex()
        self._edge_picker = EdgePicker()
        self._trace_picker = None
        self._pick_nodes.clear()
        self._pick_ys.clear()
        self._edge_items_by_key.clear()
        self._ref_items.clear()
        self._node_items.clear()
        self._compare_badge.hide()
        self._edge_items.clear()
        self._label_items.clear()
        self._content_rect = QRectF()
        self._graph_rect = QRectF()
        self._scene.clear()
        # Сцена очищена вместе с обзорным элементом: следующие данные должны
        # попасть в новую сцену.
        self._overview_item = None
        self._overview_active = False
        self._detail_visible = True
        self._overview_edges.clear()
        self._overview_nodes.clear()
        self._overview_head = None
        self._labels_visible = True
        self._selected_hash = None
        self._highlighted_label = None
        self._panning = False
        self._pan_moved = False
        self._pending_empty_click = False
        self.viewport().setCursor(QCursor(Qt.CursorShape.OpenHandCursor))

    def _show_empty_state(self) -> None:
        self._scene.setSceneRect(QRectF(-220.0, -160.0, 440.0, 320.0))
        self.fit_graph_action.setEnabled(False)
        self.viewport().setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        self.resetTransform()
        self.centerOn(0.0, 0.0)
        self.viewport().update()

    def _update_scene_rect(self) -> None:
        """Расширяет сцену вокруг содержимого.

        Ползунки скрыты, но ``QGraphicsView`` всё равно ограничивает внутренний
        сдвиг пределами ``sceneRect``. Запас в один экран с каждой стороны
        позволяет довести видимую область до любой позиции, которую разрешает
        ограничение перетаскивания (``_clamp_view_origin``).

        ``setSceneRect`` пересчитывает диапазоны прокрутки и стоит кадр, поэтому
        при зуме сцена расширяется только когда прежнего запаса перестало
        хватать: уменьшать её не нужно, показать лишнее место ползунки не дают.
        """
        content = self._content_rect
        if content.isEmpty():
            self._scene.setSceneRect(QRectF(-220.0, -160.0, 440.0, 320.0))
            return
        scale = max(self.zoom_factor, MIN_ZOOM)
        viewport = self.viewport().rect()
        pad_x = max(SCENE_MARGIN, viewport.width() / scale)
        pad_y = max(SCENE_MARGIN, viewport.height() / scale)
        target = content.adjusted(-pad_x, -pad_y, pad_x, pad_y)
        if self._scene.sceneRect().contains(target):
            return
        self._scene.setSceneRect(target)

    def _clamp_view_origin(
        self, origin: QPointF, *, current: QPointF | None = None
    ) -> QPointF:
        """Ограничивает положение окна относительно графа.

        По каждой оси видимая часть графа не меньше ``MIN_VISIBLE_SHARE`` окна;
        граф меньше этой доли остаётся виден целиком. Считается по узлам и
        рёбрам, без подписей ref: длинные подписи иначе дают утащить сами
        коммиты за край окна.

        ``current`` — текущее положение окна. Если оно уже вне допустимых
        пределов (зум под курсором у края графа), пределы расширяются до него:
        окно не возвращается скачком, но и уйти дальше не даёт.
        """
        graph = self._graph_rect
        if graph.isEmpty():
            return origin
        scale = max(self.zoom_factor, MIN_ZOOM)
        viewport = self.viewport().rect()
        x_bounds = self._clamp_bounds(
            graph.left(), graph.right(), viewport.width() / scale
        )
        y_bounds = self._clamp_bounds(
            graph.top(), graph.bottom(), viewport.height() / scale
        )
        if current is not None:
            x_bounds = (min(x_bounds[0], current.x()), max(x_bounds[1], current.x()))
            y_bounds = (min(y_bounds[0], current.y()), max(y_bounds[1], current.y()))
        return QPointF(
            min(max(origin.x(), x_bounds[0]), x_bounds[1]),
            min(max(origin.y(), y_bounds[0]), y_bounds[1]),
        )

    @staticmethod
    def _clamp_bounds(
        start: float, end: float, viewport_size: float
    ) -> tuple[float, float]:
        visible = min(end - start, viewport_size * MIN_VISIBLE_SHARE)
        return start + visible - viewport_size, end - visible

    def _scroll_by(self, dx: float, dy: float) -> None:
        """Сдвигает видимую область, удерживая граф в окне."""
        scale = max(self.zoom_factor, MIN_ZOOM)
        origin = self.mapToScene(QPoint(0, 0))
        self._apply_origin(origin - QPointF(dx / scale, dy / scale))

    def _apply_origin(self, target: QPointF, *, strict: bool = False) -> None:
        """Ставит левый верхний угол окна в ``target`` с ограничением.

        ``strict`` возвращает окно в допустимые пределы даже скачком; иначе
        уже вышедшее за них окно остаётся на месте (см. ``_clamp_view_origin``).
        """
        scale = max(self.zoom_factor, MIN_ZOOM)
        origin = self.mapToScene(QPoint(0, 0))
        clamped = self._clamp_view_origin(target, current=None if strict else origin)
        shift_x = (origin.x() - clamped.x()) * scale
        shift_y = (origin.y() - clamped.y()) * scale
        self.horizontalScrollBar().setValue(
            self.horizontalScrollBar().value() - round(shift_x)
        )
        self.verticalScrollBar().setValue(
            self.verticalScrollBar().value() - round(shift_y)
        )

    def _clamp_view(self) -> None:
        """Удерживает видимую область в допустимых пределах вокруг графа."""
        if not self._node_items:
            return
        self._apply_origin(self.mapToScene(QPoint(0, 0)))

    # --- уровни детализации ---

    def _apply_level_of_detail(self) -> None:
        """Выбирает режим отрисовки по текущему масштабу.

        Пока сцена строится порциями, обзорные данные ещё неполные: остаёмся в
        detail-режиме до ``_finish_build``.
        """
        if self._building or not self._node_items:
            self._set_overview(False)
            return
        overview = self._overview_item is not None and self._is_overview_zoom()
        self._set_overview(overview)
        self._set_labels_visible(
            not overview and self.zoom_factor >= LABEL_MIN_ZOOM
        )

    def _is_overview_zoom(self) -> bool:
        """Нужен ли обзорный режим; выход из него — с гистерезисом."""
        zoom = self.zoom_factor
        limit = OVERVIEW_EXIT_ZOOM if self._overview_active else OVERVIEW_MAX_ZOOM
        return zoom < limit

    def _set_overview(self, active: bool) -> None:
        """Переключает detail/overview и обновляет маркеры обзорного режима."""
        if self._overview_active == active:
            if active and self._overview_item is not None:
                self._overview_item.sync(
                    self.zoom_factor, self._selected_position(), self._selected_lane_color()
                )
                self._sync_overview_trace()
            return
        self._overview_active = active
        self._set_detail_visible(not active)
        item = self._overview_item
        if item is not None:
            # Скрытый элемент всё равно участвует в обходе сцены на каждом
            # кадре, поэтому вне обзорного режима он из сцены убирается.
            if active and item.scene() is not self._scene:
                self._scene.addItem(item)
            elif not active and item.scene() is self._scene:
                self._scene.removeItem(item)
            item.setVisible(active)
            item.sync(self.zoom_factor, self._selected_position(), self._selected_lane_color())
            if active:
                self._sync_overview_trace()
        self.viewport().update()

    def _set_detail_visible(self, visible: bool) -> None:
        """Скрывает или показывает элементы обычного режима.

        Переключение поштучное: группа под общим корнем ускорила бы его, но
        замедлила бы выборку элементов из индекса сцены на каждом кадре. Порог
        масштаба пересекается редко, поэтому разовая пауза предпочтительнее.
        """
        if self._detail_visible == visible:
            return
        self._detail_visible = visible
        for item in self._edge_items:
            item.setVisible(visible)
        for item in self._node_items.values():
            item.setVisible(visible)
        if visible:
            # Qt снимает отметку выбора с элемента, который был скрыт. Без этого
            # выделение пропадало после возврата из обзорного режима.
            self._restore_selected_item()

    def _restore_selected_item(self) -> None:
        """Возвращает выделение выбранному узлу после показа detail-элементов."""
        if self._selected_hash is None:
            return
        item = self._node_items.get(self._selected_hash)
        if item is None or item.isSelected():
            return
        self._scene.clearSelection()
        item.setSelected(True)

    def _set_labels_visible(self, visible: bool) -> None:
        """Скрывает подписи ref, когда их текст на экране неразборчив."""
        if self._labels_visible == visible:
            return
        self._labels_visible = visible
        for item in self._label_items:
            item.setVisible(visible)

    def _selected_position(self) -> QPointF | None:
        """Положение выбранного узла в координатах сцены для обзорного режима."""
        if self._selected_hash is None:
            return None
        item = self._node_items.get(self._selected_hash)
        return None if item is None else item.scenePos()

    # --- focus of an actual visual route, independent of commit selection ---

    @staticmethod
    def _is_branch_ref(full_ref):
        return full_ref.startswith(("refs/heads/","refs/remotes/"))

    @property
    def branch_focus_target(self):
        return self._focus_target

    def clear_branch_focus(self):
        if self._focus_target is not None:
            self._focus_target = None
            self._apply_trace()

    def _toggle_trace(self,target):
        active = self._trace_index.canonical(self._focus_target)
        picked = self._trace_index.canonical(target)
        if target == self._focus_target or (active is not None and active == picked):
            self.clear_branch_focus()
            return
        self._focus_target = target
        self._apply_trace()

    def _pick_branch_edge(self,position):
        point = self.mapToScene(position)
        scale = max(self.zoom_factor,MIN_ZOOM)
        tolerance = EDGE_PICK_RADIUS_PX/scale
        hit = self._edge_picker.pick_hit(point.x(),point.y(),tolerance)
        if self._trace_picker is not None:
            current_hit = self._trace_picker.pick_hit(point.x(),point.y(),tolerance)
            # If two real edges coincide on-screen, a click on the visible
            # highlighted stroke should turn it off, not jump to the hidden
            # neighbor. A distinctly closer other edge still switches routes.
            if current_hit is not None and (
                hit is None or sqrt(current_hit[0]) <= sqrt(hit[0])+.5/scale
            ):
                return current_hit[1]
        return hit[1] if hit is not None else None

    def _apply_trace(self):
        self._trace_picker = None
        if self._building:
            self._trace.replace()
        else:
            nodes,edges = self._trace_index.trace(self._focus_target)
            self._trace.replace(nodes,edges)
            if edges:
                picker = EdgePicker()
                for key in edges:
                    picker.add(self._trace_index.edges[key])
                picker.finish()
                self._trace_picker = picker
        self._overview_ref_pixmap_key = None
        if self._overview_active:
            self._sync_overview_trace()
        self.viewport().update()

    def _sync_overview_trace(self):
        item = self._overview_item
        if item is None or item.focus_revision == self._trace.revision:
            return
        active = self._trace.active and (
            len(self._trace.nodes)<len(self._node_items) or len(self._trace.edges)<len(self._edge_items))
        edges, nodes = {}, {}
        if active:
            # Build the bright aggregate only when the focus/LOD changes,
            # never in a paint or mouse-move handler.
            for key in self._trace.edges:
                edge = self._edge_items_by_key[key]
                lane = self._node_items[key[1]].node.lane % len(_LANE_COLORS)
                path = edges.get(lane)
                if path is None:
                    path = edges[lane] = QPainterPath()
                path.addPath(edge.path())
            for oid in self._trace.nodes:
                node = self._node_items[oid].node
                lane = node.lane % len(_LANE_COLORS)
                nodes.setdefault(lane,[]).append(QPointF(node.x,node.y))
        item.set_trace(self._trace.revision, active,
                       [(self._lane_color(lane),path) for lane,path in sorted(edges.items())],
                       [(self._lane_color(lane),QPolygonF(points)) for lane,points in sorted(nodes.items())])

    def _selected_lane_color(self):
        item = self._node_items.get(self._selected_hash)
        return self._lane_color(item.node.lane) if item is not None else None

    # --- выбор и попадание мышью ---

    def _select_commit(self, item: _CommitNodeItem, *, emit: bool) -> None:
        self._scene.clearSelection()
        item.setSelected(True)
        self._selected_hash = item.commit_hash
        self._pending_selection = None
        if self._overview_item is not None:
            self._overview_item.set_selection(item.scenePos(), self._lane_color(item.node.lane))
        if emit:
            self.commit_selected.emit(item.commit_hash)

    def _clear_selection(self) -> None:
        self._scene.clearSelection()
        self._selected_hash = None
        self._pending_selection = None
        if self._overview_item is not None:
            self._overview_item.set_selection(None)

    def _select_tag_label(self, item: _RefLabelItem) -> None:
        """Сообщает выбранный тег; коммит и масштаб остаются как были."""
        self.highlight_tag(item.label.full_name)
        self.tag_selected.emit(item.label.full_name)

    def _ref_at(self, position):
        if self.zoom_factor < LABEL_MIN_ZOOM and not self._building and self._ref_ys:
            font = self.font()
            font.setPointSizeF(LABEL_FONT_SIZE)
            metrics = QFontMetrics(font,self.viewport())
            key = (font.key(),metrics.height(),self.logicalDpiX(),self.logicalDpiY())
            for group,label,_,box in self._layout_overview_refs(metrics,key):
                if box.contains(QPointF(position)):
                    return label,group.commit_hash
        item = self.itemAt(position)
        while item is not None:
            if isinstance(item, _RefLabelItem):
                return item.label,item.commit_hash
            item = item.parentItem()
        return None

    def _node_at(self, position: QPoint) -> _CommitNodeItem | None:
        """Узел под точкой окна с учётом текущего режима отрисовки."""
        if self._overview_active:
            return self._overview_node_at(position)
        return self._commit_item_at(position)

    def _overview_node_at(self, position: QPoint, *, radius=OVERVIEW_PICK_RADIUS_PX) -> _CommitNodeItem | None:
        # A sorted row index keeps nearest-node picking local even with very
        # large histories; the tolerance is specified in screen pixels.
        point = self.mapToScene(position)
        limit = radius/max(self.zoom_factor,MIN_ZOOM)
        first = bisect_left(self._pick_ys,point.y()-limit)
        last = bisect_right(self._pick_ys,point.y()+limit)
        best = None
        best_distance = limit*limit
        for node in self._pick_nodes[first:last]:
            dx,dy = node.x-point.x(),node.y-point.y()
            distance = dx*dx+dy*dy
            if distance <= best_distance:
                best_distance = distance
                best = self._node_items[node.commit_hash]
        return best

    def _commit_item_at(self, position: QPoint) -> _CommitNodeItem | None:
        item = self.itemAt(position)
        while item is not None:
            if isinstance(item, _CommitNodeItem):
                return item
            item = item.parentItem()
        return None

    def _start_pan(self, event) -> None:
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self._panning = True
        self._pan_start = event.position().toPoint()
        self.viewport().setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
        event.accept()

    def _zoom_by(self, factor: float, *, anchor: QPoint | None = None) -> None:
        """Меняет масштаб, оставляя точку под ``anchor`` на месте.

        ``anchor`` — точка окна (для колеса — позиция курсора). С явной точкой
        масштаб меняется вокруг неё: если она внутри или непосредственно рядом
        с границами узлов графа, точка остаётся на месте. Вне этих границ (в том числе на выступающих
        длинных метках refs) граф удерживается так же, как при перетаскивании. Без точки
        масштабируется центр окна с прежним ограничением.
        """
        if not self._node_items:
            return
        current = self.zoom_factor
        if current <= 0:
            return
        target = max(MIN_ZOOM, min(MAX_ZOOM, current * factor))
        ratio = target / current
        if abs(ratio - 1.0) < 1e-9:
            return

        explicit_anchor = anchor is not None
        if anchor is None:
            anchor = self.viewport().rect().center()
        before = self.mapToScene(anchor)
        # Long ref badges may extend far beyond every commit/edge. Anchoring
        # there must not progressively zoom all actual history out of view.
        anchor_rect = self._graph_rect.adjusted(-NODE_RADIUS, -NODE_RADIUS, NODE_RADIUS, NODE_RADIUS)
        on_graph = explicit_anchor and anchor_rect.contains(before)
        self.scale(ratio, ratio)
        self._update_scene_rect()
        # translate сдвигает сцену ровно настолько, чтобы точка под курсором
        # осталась под ним; в отличие от centerOn он не округляет до пикселя.
        after = self.mapToScene(anchor)
        delta = after - before
        self.translate(delta.x(), delta.y())
        if not on_graph:
            # On the empty canvas / overhanging label, preserve the anchor
            # where possible but retain the same visible-graph bounds as pan.
            self._apply_origin(self.mapToScene(QPoint(0, 0)), strict=True)
        self._apply_level_of_detail()

    def _add_ref_labels(
        self,
        node_item: _CommitNodeItem,
        labels: Sequence[_LabelSpec],
        lane_color: QColor,
    ) -> None:
        if not labels:
            return
        label_items = [_RefLabelItem(label, lane_color, focus=self._trace,
                                     commit_hash=node_item.commit_hash) for label in labels]
        for label_item in label_items:
            self._ref_items[label_item.label.full_name] = label_item
        # Keep the primary ref above its own commit; stacking badges above
        # one another used to cover an earlier commit on the same lane.
        x = -label_items[0].boundingRect().width() / 2
        for item in label_items:
            item.setParentItem(node_item)
            size = item.boundingRect()
            item.setPos(x, -NODE_RADIUS - 3 - size.height())
            x += size.width() + LABEL_GAP
        self._label_items.extend(label_items)
        for item in label_items:
            item.setVisible(self._labels_visible)

    def _display_labels(
        self,
        nodes: Sequence[GraphNode],
        ref_labels: Mapping[str, Sequence[RefLabel]] | None,
    ) -> dict[str, tuple[_LabelSpec, ...]]:
        if ref_labels is not None:
            return {
                node.commit_hash: self._labels_from_ref_labels(
                    ref_labels.get(node.commit_hash, ())
                )
                for node in nodes
            }
        return {
            node.commit_hash: self._labels_from_refs(node.refs) for node in nodes
        }

    @staticmethod
    def _labels_from_ref_labels(labels: Sequence[RefLabel]) -> tuple[_LabelSpec, ...]:
        result: list[_LabelSpec] = []
        for label in labels:
            if label.kind is RefKind.DETACHED_HEAD:
                result.append(
                    _LabelSpec("HEAD (detached)", label.full_name, False, True)
                )
            elif label.kind is RefKind.REMOTE_BRANCH:
                if label.name.endswith("/HEAD"):
                    continue
                result.append(_LabelSpec(label.name, label.full_name, True, False))
            elif label.kind is RefKind.TAG:
                result.append(
                    _LabelSpec(
                        f"{label.name} (tag)",
                        label.full_name,
                        False,
                        False,
                        True,
                    )
                )
            else:
                text = (
                    f"HEAD → {label.name}" if label.is_current else label.name
                )
                result.append(
                    _LabelSpec(text, label.full_name, False, label.is_current)
                )
        return tuple(result)

    @staticmethod
    def _labels_from_refs(refs: Sequence[str]) -> tuple[_LabelSpec, ...]:
        has_head = "HEAD" in refs
        has_local_branch = any(ref.startswith("refs/heads/") for ref in refs)
        result: list[_LabelSpec] = []

        for ref in refs:
            if ref == "HEAD":
                if not has_local_branch:
                    result.append(_LabelSpec("HEAD (detached)", "HEAD", False, True))
                continue
            if ref.startswith("refs/heads/"):
                name = ref.removeprefix("refs/heads/")
                text = f"HEAD → {name}" if has_head else name
                result.append(_LabelSpec(text, ref, False, has_head))
                continue
            if ref.startswith("refs/remotes/"):
                if ref.endswith("/HEAD"):
                    continue
                name = ref.removeprefix("refs/remotes/")
                result.append(_LabelSpec(name, ref, True, False))
                continue
            if ref.startswith("refs/tags/"):
                name = ref.removeprefix("refs/tags/")
                result.append(
                    _LabelSpec(f"{name} (tag)", ref, False, False, True)
                )
        return tuple(result)

    @staticmethod
    def _tooltip(node: GraphNode, commit: Commit | None) -> str:
        short_hash = commit.short_hash if commit is not None else node.commit_hash[:7]
        parts = [mono_span(short_hash)]
        if commit is not None:
            if commit.author_name:
                parts.append(html.escape(commit.author_name))
            if commit.subject:
                parts.append(f"<i>{html.escape(commit.subject)}</i>")
            parts.append(
                html.escape(commit.committed_at.strftime("%d.%m.%Y %H:%M %z"))
            )
        else:
            parts.append(mono_span(node.commit_hash))
        return "<br>".join(parts)

    @staticmethod
    def _lane_color(lane: int) -> QColor:
        return QColor(_LANE_COLORS[lane % len(_LANE_COLORS)])


def _selection_glow(painter, center, radius, color):
    """A small lane-colored radial halo; only a selected commit draws one."""
    dark = colors()["canvas"] == "#10101b"
    glow = QColor(color).lighter(130) if dark else QColor(color)
    gradient = QRadialGradient(center,radius)
    for position,alpha in ((0.,0),(.38,145),(.57,98),(.78,30),(1.,0)):
        tint = QColor(glow)
        tint.setAlpha(alpha if dark else round(alpha*.85))
        gradient.setColorAt(position,tint)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(gradient)
    painter.drawEllipse(center,radius,radius)


def _dim_ref_color(color, amount=.18):
    """Muted lane tint with readable text, rather than fading both together."""
    surface = QColor(colors()["canvas"])
    return QColor.fromRgbF(
        surface.redF()*(1-amount)+color.redF()*amount,
        surface.greenF()*(1-amount)+color.greenF()*amount,
        surface.blueF()*(1-amount)+color.blueF()*amount,
    )


class _CompareAnchorBadge(QWidget):
    """One mouse-transparent, DPI-logical marker; no scene or layout mutation."""
    def __init__(self,parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setObjectName("compare_anchor_badge")
        self.setAccessibleName(tr('Точка A сравнения'))
        self._side,self._offset = "left",COMPARE_BADGE_SIZE//2
        self.hide()

    def place(self,rect,side,offset):
        if self.geometry()!=rect:
            self.setGeometry(rect)
        if (side,offset)!=(self._side,self._offset):
            self._side,self._offset=side,offset
            self.update()
        if self.isHidden():
            self.show()
            self.raise_()

    def paintEvent(self,event):
        size,leader=COMPARE_BADGE_SIZE,COMPARE_BADGE_LEADER
        c=colors()
        badge=QRectF(0,leader if self._side=="below" else 0,size,size)
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(c["accent"]),1.2,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap))
        if self._side=="left":
            p.drawLine(QPointF(size-1,self._offset),QPointF(size+leader-1,self._offset))
        elif self._side=="above":
            p.drawLine(QPointF(self._offset,size-1),QPointF(self._offset,size+leader-1))
        else:
            p.drawLine(QPointF(self._offset,0),QPointF(self._offset,leader+1))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(c["selected"]))
        p.drawRoundedRect(badge,4,4)
        p.setPen(QColor(c["text"]))
        p.setFont(mono_font(points=9))
        p.drawText(badge,Qt.AlignmentFlag.AlignCenter,"A")
        p.end()


class _CommitNodeItem(QGraphicsItem):
    """Узел коммита: круг с признаками merge/текущего HEAD и выделением."""

    def __init__(
        self,
        node: GraphNode,
        color: QColor,
        *,
        is_merge: bool,
        is_head: bool,
        is_compare_base: bool = False,
        commit: Commit | None,
        tooltip: str,
        focus: FocusState | None = None,
    ) -> None:
        super().__init__()
        self._focus = focus if focus is not None else FocusState()
        self.node = node
        self.commit_hash = node.commit_hash
        self.commit = commit
        self._is_merge = is_merge
        self._is_head = is_head
        self._is_compare_base = is_compare_base
        self._radius = NODE_RADIUS + (MERGE_RADIUS_BONUS if is_merge else 0.0)
        # Перья и кисти не меняются за время жизни элемента: создавать их на
        # каждый кадр дорого, когда элементов тысячи.
        self._selection_pen = QPen(QColor("#ffffff"),1.4)
        self._head_pen = QPen(color.lighter(140), 2.0)
        self._body_brush = QBrush(color)
        self._body_pen = QPen(color.darker(140), 1.2)
        self._merge_brush = QBrush(QColor("#ffffff"))

        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptHoverEvents(True)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setZValue(2.0)
        self.setToolTip(tooltip)

    def set_caption(self, subject, has_ref, font, metrics):
        self._caption_font = font
        self.caption = metrics.elidedText(subject, Qt.TextElideMode.ElideRight, 116)
        self.has_ref = has_ref

    def set_compare_base(self, is_compare_base: bool) -> None:
        """Включает или выключает отдельную метку точки сравнения A."""
        if self._is_compare_base == is_compare_base:
            return
        self._is_compare_base = is_compare_base
        self.update()

    @property
    def is_compare_base(self) -> bool:
        """Помечен ли узел как точка сравнения A."""
        return self._is_compare_base

    def boundingRect(self) -> QRectF:
        radius = self._radius + 10.0
        return QRectF(-radius, -radius, 150.0 + radius, 2.0 * radius)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        radius = self._radius + 2.0
        path.addEllipse(QPointF(0.0, 0.0), radius, radius)
        return path

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        selected = self.isSelected()
        opacity = painter.opacity()
        dim = self._focus.active and self.commit_hash not in self._focus.nodes and not selected
        if getattr(self,"caption","") and QStyleOptionGraphicsItem.levelOfDetailFromTransform(painter.worldTransform()) >= 0.9:
            painter.setPen(QColor(colors()["muted" if dim else "text"]))
            painter.setFont(self._caption_font)
            painter.drawText(QRectF(12,-10,124,20), Qt.AlignmentFlag.AlignVCenter, self.caption)
        if dim:
            painter.setOpacity(opacity*TRACE_DIM_OPACITY)
        if selected:
            _selection_glow(painter,QPointF(),self._radius+8.5,self._body_brush.color())

        if self._is_head and not selected:
            painter.setPen(self._head_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(0.0, 0.0), self._radius + 2.5, self._radius + 2.5)

        painter.setBrush(self._body_brush)
        painter.setPen(self._body_pen)
        painter.drawEllipse(QPointF(0.0, 0.0), self._radius, self._radius)

        if self._is_merge:
            painter.setBrush(self._merge_brush)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(0.0, 0.0), 2.8, 2.8)
        if selected:
            painter.setPen(self._selection_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(),self._radius+1.4,self._radius+1.4)
        painter.setOpacity(opacity)

    def itemChange(self, change, value):  # noqa: N802 (Qt API)
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            self.update()
        return super().itemChange(change, value)


def _trace_edge(path, edge):
    x, y = edge.points[0]
    px, py = edge.points[-1]
    if x == px:
        path.lineTo(px,py)
    else:
        bend = min(py-y, ROW_HEIGHT)*0.82
        path.cubicTo(x, y+bend, px, y, px, y+bend)
        path.lineTo(px,py)


class _GraphEdgeItem(QGraphicsPathItem):
    """Ребро к родителю; вторые и следующие рёбра merge рисуются штриховой линией."""

    def __init__(self, edge: GraphEdge, color: QColor, *, dashed: bool,
                 focus: FocusState | None = None) -> None:
        super().__init__()
        self.key = (edge.child_hash,edge.parent_hash)
        self._focus = focus if focus is not None else FocusState()
        path = QPainterPath()
        first_x, first_y = edge.points[0]
        path.moveTo(QPointF(first_x, first_y))
        _trace_edge(path, edge)
        self.setPath(path)

        pen = QPen(color, 2.0 if not dashed else 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCosmetic(True)
        if dashed:
            pen.setStyle(Qt.PenStyle.DashLine)
        self.setPen(pen)
        self.setBrush(Qt.BrushStyle.NoBrush)
        self.setZValue(0.0)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def paint(self,painter,option,widget=None):
        opacity = painter.opacity()
        if self._focus.active and self.key not in self._focus.edges:
            painter.setOpacity(opacity*TRACE_DIM_OPACITY)
        super().paint(painter,option,widget)
        painter.setOpacity(opacity)


class _RefLabelItem(QGraphicsItem):
    """Компактная подпись ref; текущая ветка отличается заливкой и текстом HEAD →."""

    def __init__(self, label: _LabelSpec, lane_color: QColor, *,
                 focus: FocusState | None = None, commit_hash: str = "") -> None:
        super().__init__()
        self.label = label
        self.commit_hash = commit_hash
        self._focus = focus if focus is not None else FocusState()

        font = QFont()
        font.setPointSizeF(LABEL_FONT_SIZE)
        font.setBold(label.is_current)
        self._font = font
        metrics = QFontMetricsF(font)
        text_width = metrics.horizontalAdvance(label.text)
        self._text_width = max(text_width, 8.0)
        self._height = max(metrics.height(), 13.0) + 2.0 * LABEL_PADDING_Y
        self._width = self._text_width + 2.0 * LABEL_PADDING_X

        # Геометрия и оформление подписи постоянны: заполняем их один раз,
        # чтобы paint не создавал путь и цвета на каждый кадр.
        self._text_rect = self.boundingRect().adjusted(0.5, 0.5, -0.5, -0.5)
        radius = min(
            self._text_rect.height() / 2.0, self._text_rect.width() / 2.0
        )
        self._path = QPainterPath()
        # Tag size and typography remain unchanged. The compact rounded
        # rectangle and lane tint match the already accepted overview badge.
        if label.is_tag:
            radius = min(radius, 4.0)
        self._path.addRoundedRect(self._text_rect, radius, radius)

        if label.is_current:
            self._fill = QBrush(lane_color)
            border = QPen(lane_color.darker(140), 1.0)
            self._text_color = QColor("#ffffff")
        elif label.is_tag:
            # Цвет дорожки, как в обзоре. Форма и (tag) отличают тег от ветки;
            # выделение по-прежнему рисуется отдельной контрастной рамкой.
            self._fill = QBrush(lane_color.lighter(168))
            border = QPen(Qt.PenStyle.NoPen)
            self._text_color = QColor("#161529")
        elif label.is_remote:
            self._fill = QBrush(QColor("#ffffff"))
            border = QPen(QColor("#94a3b8"), 1.0, Qt.PenStyle.DashLine)
            self._text_color = QColor("#475569")
        else:
            self._fill = QBrush(lane_color.lighter(175))
            border = QPen(lane_color, 0.8)
            self._text_color = QColor("#334155")
        border.setCosmetic(True)
        self._border = border
        # Выделенная метка тега: более толстая тёмная рамка. Геометрия не
        # меняется, поэтому размеры сцены и попадание мышью остаются прежними.
        self._highlight_pen = QPen(QColor("#0f172a"), 2.2)
        self._highlight_pen.setCosmetic(True)
        self._highlighted = False

        self.setZValue(1.0)
        self.setToolTip(label.full_name or label.text)

    def set_highlighted(self, highlighted: bool) -> None:
        """Включает или выключает визуальное выделение метки."""
        if self._highlighted == highlighted:
            return
        self._highlighted = highlighted
        self.update()

    @property
    def is_highlighted(self) -> bool:
        return self._highlighted

    def boundingRect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._width, self._height)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        # Кисть и перо выставляются явно: drawPath и заливает, и обводит путь,
        # поэтому от унаследованной кисти не должно зависеть ничего.
        dim = self._focus.active and self.commit_hash not in self._focus.nodes and not self._highlighted
        if dim:
            painter.setBrush(_dim_ref_color(self._fill.color()))
            pen = QPen(self._border)
            if pen.style() != Qt.PenStyle.NoPen:
                pen.setColor(_dim_ref_color(pen.color(),.40))
            painter.setPen(pen)
        else:
            painter.setBrush(self._fill)
            painter.setPen(self._highlight_pen if self._highlighted else self._border)
        painter.drawPath(self._path)
        painter.setFont(self._font)
        painter.setPen(QColor(colors()["muted"]) if dim else self._text_color)
        painter.drawText(
            self._text_rect,
            int(Qt.AlignmentFlag.AlignCenter),
            self.label.text,
        )


class _GraphOverviewItem(QGraphicsItem):
    """Обзорный режим: весь граф рисуется несколькими примитивами.

    Кадр с тысячами отдельных ``QGraphicsItem`` стоит десятки и сотни
    миллисекунд, хотя при сильном отдалении геометрия уже субпиксельная. Здесь
    рёбра каждой дорожки сведены в один путь, а узлы — в один набор точек на
    цвет, поэтому время кадра не зависит от размера истории.

    Подписи ref, маркеры merge и кольцо HEAD в этом режиме не рисуются: они
    неразличимы на таком масштабе. Остаются маркеры HEAD и выделения — уже
    постоянного размера в пикселях окна, чтобы выбор не терялся.
    """

    def __init__(
        self,
        content_rect: QRectF,
        edges: Sequence[tuple[QColor, QPainterPath]],
        nodes: Sequence[tuple[QColor, QPolygonF]],
        *,
        head_position: QPointF | None,
    ) -> None:
        super().__init__()
        self._rect = QRectF(content_rect)
        self._edges: list[tuple[QPen, QPainterPath]] = [
            (self._edge_pen(color), path) for color, path in edges
        ]
        self._nodes: list[tuple[QPen, QPolygonF]] = [
            (self._dot_pen(color), points) for color, points in nodes
        ]
        self._head_position = head_position
        self._selection_position: QPointF | None = None
        self._selection_color = QColor(colors()["accent"])
        self.focus_revision = -1
        self._trace_active = False
        self._trace_edges = []
        self._trace_nodes = []
        self._zoom = 1.0

        self._head_pen = QPen(QColor("#ffffff"), 2.0)
        self._head_pen.setCosmetic(True)
        self._selection_pen = QPen(QColor("#ffffff"),1.3)
        self._selection_pen.setCosmetic(True)

        self.setZValue(-1.0)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    @staticmethod
    def _edge_pen(color: QColor) -> QPen:
        """Ребро — волосок в один пиксель окна независимо от масштаба."""
        pen = QPen(color, 0.0)
        pen.setCosmetic(True)
        return pen

    @staticmethod
    def _dot_pen(color: QColor) -> QPen:
        """Узел — точка диаметром с обычный узел в координатах сцены."""
        pen = QPen(color, 2.0 * NODE_RADIUS)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        return pen

    def sync(self, zoom: float, selection: QPointF | None, color: QColor | None = None) -> None:
        """Передаёт текущий масштаб: от него зависит размер маркеров."""
        self._selection_position = selection
        if color is not None:
            self._selection_color = QColor(color)
        zoom = max(zoom, MIN_ZOOM)
        if zoom != self._zoom:
            # Радиус маркеров задан в пикселях окна, поэтому его проекция в
            # координатах сцены меняется вместе с масштабом.
            self.prepareGeometryChange()
            self._zoom = zoom
        self.update()

    def refresh_appearance(self) -> None:
        self.update()

    def set_trace(self,revision,active,edges,nodes):
        self.focus_revision = revision
        self._trace_active = active
        self._trace_edges = [(self._edge_pen(color),path) for color,path in edges]
        self._trace_nodes = [(self._dot_pen(color),points) for color,points in nodes]
        self.update()

    def set_selection(self, position: QPointF | None, color: QColor | None = None) -> None:
        self._selection_position = position
        if color is not None:
            self._selection_color = QColor(color)
        self.update()

    def boundingRect(self) -> QRectF:
        pad = OVERVIEW_MARKER_RADIUS_PX * 2.0 / max(self._zoom, MIN_ZOOM) + 2.0
        return self._rect.adjusted(-pad, -pad, pad, pad)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        opacity = painter.opacity()
        if self._trace_active:
            painter.setOpacity(opacity*TRACE_DIM_OPACITY)
        for pen, path in self._edges:
            painter.setPen(pen)
            painter.drawPath(path)
        for pen, points in self._nodes:
            painter.setPen(pen)
            painter.drawPoints(points)
        painter.setOpacity(opacity)
        if self._trace_active:
            for pen,path in self._trace_edges:
                painter.setPen(pen)
                painter.drawPath(path)
            for pen,points in self._trace_nodes:
                painter.setPen(pen)
                painter.drawPoints(points)

        radius = OVERVIEW_MARKER_RADIUS_PX / max(self._zoom, MIN_ZOOM)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._head_position is not None:
            painter.setPen(self._head_pen)
            painter.drawEllipse(self._head_position, radius, radius)
        if self._selection_position is not None:
            _selection_glow(painter,self._selection_position,radius*2,self._selection_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._selection_color)
            painter.drawEllipse(self._selection_position,radius*.7,radius*.7)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(self._selection_pen)
            painter.drawEllipse(self._selection_position,radius,radius)
        painter.restore()
