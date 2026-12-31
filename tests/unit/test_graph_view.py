"""GUI-тесты GraphView: отображение, выбор, масштаб, панорамирование и пустое состояние."""

import time
from dataclasses import replace
from datetime import datetime, timezone

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QContextMenuEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGraphicsPathItem

from git_visualizer.domain.enums import RefKind
from git_visualizer.domain.models import (
    Commit,
    GraphEdge,
    GraphLayout,
    GraphNode,
    RefLabel,
)
from git_visualizer.presentation.widgets.graph_view import (
    COMPARE_BADGE_SIZE,
    EMPTY_STATE_TEXT,
    LABEL_MIN_ZOOM,
    MAX_ZOOM,
    MIN_VISIBLE_SHARE,
    MIN_ZOOM,
    OVERVIEW_EXIT_ZOOM,
    OVERVIEW_MAX_ZOOM,
    REVEAL_MIN_ZOOM,
    ZOOM_STEP,
    GraphView,
    GraphViewState,
)

NOW = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)


def h(label: str) -> str:
    return label.ljust(40, "0")


def make_commit(label: str, subject: str = "Subject") -> Commit:
    commit_hash = h(label)
    return Commit(
        hash=commit_hash,
        short_hash=commit_hash[:7],
        parent_hashes=(),
        author_name="Test Author",
        author_email="author@example.com",
        authored_at=NOW,
        committer_name="Test Author",
        committer_email="author@example.com",
        committed_at=NOW,
        subject=subject,
        body="",
    )


MERGE = h("merge")
FEATURE = h("feature")
ROOT = h("root")


def make_layout() -> GraphLayout:
    merge = GraphNode(commit_hash=MERGE, x=0.0, y=0.0, lane=0)
    feature = GraphNode(commit_hash=FEATURE, x=40.0, y=40.0, lane=1)
    root = GraphNode(commit_hash=ROOT, x=0.0, y=80.0, lane=0)
    return GraphLayout(
        nodes=(merge, feature, root),
        edges=(
            GraphEdge(
                child_hash=MERGE,
                parent_hash=FEATURE,
                points=((0.0, 0.0), (0.0, 20.0), (40.0, 20.0), (40.0, 40.0)),
            ),
            GraphEdge(
                child_hash=MERGE,
                parent_hash=ROOT,
                points=((0.0, 0.0), (0.0, 80.0)),
            ),
            GraphEdge(
                child_hash=FEATURE,
                parent_hash=ROOT,
                points=((40.0, 40.0), (40.0, 60.0), (0.0, 60.0), (0.0, 80.0)),
            ),
        ),
    )


def make_ref_labels() -> dict[str, tuple[RefLabel, ...]]:
    return {
        MERGE: (
            RefLabel(
                name="main",
                full_name="refs/heads/main",
                kind=RefKind.LOCAL_BRANCH,
                is_current=True,
            ),
        ),
        FEATURE: (
            RefLabel(
                name="feature/login",
                full_name="refs/heads/feature/login",
                kind=RefKind.LOCAL_BRANCH,
            ),
            RefLabel(
                name="origin/feature/login",
                full_name="refs/remotes/origin/feature/login",
                kind=RefKind.REMOTE_BRANCH,
            ),
        ),
        ROOT: (
            RefLabel(
                name="origin/main",
                full_name="refs/remotes/origin/main",
                kind=RefKind.REMOTE_BRANCH,
            ),
            RefLabel(
                name="v1",
                full_name="refs/tags/v1",
                kind=RefKind.TAG,
            ),
        ),
    }


def make_view(qt_app) -> GraphView:
    view = GraphView()
    view.resize(640, 480)
    view.set_graph(
        make_layout(),
        commits=(
            make_commit("merge", "Merge subject"),
            make_commit("feature"),
            make_commit("root"),
        ),
        ref_labels=make_ref_labels(),
    )
    view.show()
    qt_app.processEvents()
    return view


def test_empty_state(qt_app) -> None:
    view = GraphView()
    view.resize(400, 300)

    view.set_graph(GraphLayout())

    assert view.is_empty
    assert view.commit_count == 0
    assert view.edge_count == 0
    assert view.selected_commit_hash is None
    assert not view.fit_graph_action.isEnabled()
    assert view.viewport().cursor().shape() == Qt.CursorShape.ArrowCursor
    assert not view.grab().isNull()
    assert EMPTY_STATE_TEXT == "История пуста"
    view.close()


def test_graph_is_rendered_with_nodes_edges_and_labels(qt_app) -> None:
    view = make_view(qt_app)

    assert view.commit_count == 3
    assert view.edge_count == 3
    assert not view.is_empty

    texts = [
        item.label.text
        for item in view.scene().items()
        if hasattr(item, "label")
    ]
    assert "HEAD → main" in texts
    assert "feature/login" in texts
    assert "origin/feature/login" in texts
    assert "origin/main" in texts
    assert "v1 (tag)" in texts

    node_items = [
        item for item in view.scene().items() if hasattr(item, "commit_hash")
    ]
    merge_item = next(item for item in node_items if item.commit_hash == MERGE)
    assert "Merge subject" in merge_item.toolTip()
    assert "Test Author" in merge_item.toolTip()

    edge_styles = [
        item.pen().style()
        for item in view.scene().items()
        if isinstance(item, QGraphicsPathItem)
    ]
    assert Qt.PenStyle.DashLine in edge_styles
    assert Qt.PenStyle.SolidLine in edge_styles
    view.close()


def test_single_click_selects_node_and_emits_hash(qt_app) -> None:
    view = make_view(qt_app)
    received: list[str] = []
    view.commit_selected.connect(received.append)

    point = view.mapFromScene(QPointF(0.0, 0.0))
    assert view.viewport().rect().contains(point)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)

    assert view.selected_commit_hash == MERGE
    assert received == [MERGE]

    assert view.select_commit(ROOT)
    assert view.selected_commit_hash == ROOT
    assert not view.select_commit(h("missing"))
    view.close()


def find_label_item(view: GraphView, full_name: str):
    return next(
        item
        for item in view._label_items
        if item.label.full_name == full_name
    )


def label_center(view: GraphView, item) -> QPoint:
    point = view.mapFromScene(item.sceneBoundingRect().center())
    assert view.viewport().rect().contains(point)
    return point


def make_two_tags_refs() -> dict[str, tuple[RefLabel, ...]]:
    labels = make_ref_labels()
    return {
        **labels,
        ROOT: (
            *labels[ROOT],
            RefLabel(name="v2", full_name="refs/tags/v2", kind=RefKind.TAG),
        ),
    }


def test_click_on_tag_label_emits_full_ref_without_selecting_commit(qt_app) -> None:
    view = show_view(make_layout(), ref_labels=make_ref_labels())
    tags: list[str] = []
    commits: list[str] = []
    view.tag_selected.connect(tags.append)
    view.commit_selected.connect(commits.append)
    tag_label = find_label_item(view, "refs/tags/v1")

    QTest.mouseClick(
        view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=label_center(view, tag_label),
    )

    assert tags == ["refs/tags/v1"]
    # Клик по метке не активирует выбор соседнего/родительского коммита.
    assert commits == []
    assert view.selected_commit_hash is None
    assert view.highlighted_tag_ref == "refs/tags/v1"
    assert tag_label.is_highlighted
    view.close()


def test_click_on_second_tag_of_same_commit_reports_that_exact_tag(qt_app) -> None:
    view = show_view(make_layout(), ref_labels=make_two_tags_refs())
    tags: list[str] = []
    view.tag_selected.connect(tags.append)
    first = find_label_item(view, "refs/tags/v1")
    second = find_label_item(view, "refs/tags/v2")
    assert first.sceneBoundingRect() != second.sceneBoundingRect()

    QTest.mouseClick(
        view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=label_center(view, second),
    )

    assert tags == ["refs/tags/v2"]
    assert view.highlighted_tag_ref == "refs/tags/v2"
    assert second.is_highlighted
    assert not first.is_highlighted
    view.close()


def test_click_on_branch_ref_traces_canonical_route_without_selecting_commit(qt_app) -> None:
    view = show_view(make_layout(), ref_labels=make_ref_labels())
    tags: list[str] = []
    commits: list[str] = []
    view.tag_selected.connect(tags.append)
    view.commit_selected.connect(commits.append)
    branch_label = find_label_item(view, "refs/heads/feature/login")
    view.select_commit(MERGE)
    point = label_center(view, branch_label)

    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)

    assert tags == []
    assert commits == []
    assert view.selected_commit_hash == MERGE
    assert view.branch_focus_target.ref == "refs/heads/feature/login"
    assert view._trace.nodes == {MERGE, FEATURE, ROOT}
    assert view._trace.edges == {(MERGE, FEATURE), (FEATURE, ROOT)}

    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert view.branch_focus_target is None
    assert view.selected_commit_hash == MERGE
    view.close()


def test_reveal_tag_centers_commit_keeps_zoom_and_highlights_label(qt_app) -> None:
    view = show_view(make_layout(), ref_labels=make_ref_labels())
    view.zoom_in()
    view.zoom_in()
    qt_app.processEvents()
    zoom_before = view.zoom_factor
    tag_label = find_label_item(view, "refs/tags/v1")

    assert view.reveal_tag(ROOT, "refs/tags/v1")

    assert abs(view.zoom_factor - zoom_before) < 1e-9
    center = view.viewport().rect().center()
    node_position = view.mapFromScene(QPointF(0.0, 80.0))
    assert abs(node_position.x() - center.x()) <= 1
    assert abs(node_position.y() - center.y()) <= 1
    assert view.highlighted_tag_ref == "refs/tags/v1"
    assert tag_label.is_highlighted
    assert not view.reveal_tag(h("missing"), "refs/tags/v1")
    view.close()


def test_reveal_tag_makes_hidden_labels_readable_without_fit(qt_app) -> None:
    view = show_view(make_layout(), ref_labels=make_ref_labels())
    while view.zoom_factor >= LABEL_MIN_ZOOM:
        view.zoom_out()
    qt_app.processEvents()
    assert not view._labels_visible

    assert view.reveal_tag(ROOT, "refs/tags/v1")

    assert view.zoom_factor >= LABEL_MIN_ZOOM
    assert view._detail_visible
    assert view._labels_visible
    assert find_label_item(view, "refs/tags/v1").isVisible()
    assert view.highlighted_tag_ref == "refs/tags/v1"
    view.close()


def test_center_on_commit_raises_tiny_zoom_only_on_request(qt_app) -> None:
    view = show_view(make_layout(), ref_labels=make_ref_labels())
    while view.zoom_factor > 0.02:
        view._zoom_by(0.5)
    qt_app.processEvents()
    zoom_before = view.zoom_factor
    assert zoom_before < REVEAL_MIN_ZOOM

    # Обычный вызов масштаб не меняет: он сохраняет вид пользователя.
    assert view.center_on_commit(ROOT)
    assert abs(view.zoom_factor - zoom_before) < 1e-9

    # Переход «Показать на графе» доводит масштаб до читаемого и центрирует узел.
    assert view.center_on_commit(ROOT, ensure_visible=True)
    assert view.zoom_factor >= REVEAL_MIN_ZOOM
    assert view._detail_visible
    center = view.viewport().rect().center()
    node_position = view.mapFromScene(QPointF(0.0, 80.0))
    assert abs(node_position.x() - center.x()) <= 1
    assert abs(node_position.y() - center.y()) <= 1
    view.close()


def test_reveal_tag_raises_tiny_zoom_without_ref_labels(qt_app) -> None:
    # У коммита может не быть подписей ref: масштаб всё равно должен стать читаемым.
    view = show_view(make_layout(), ref_labels={})
    while view.zoom_factor > 0.02:
        view._zoom_by(0.5)
    qt_app.processEvents()
    assert view.zoom_factor < REVEAL_MIN_ZOOM

    assert view.reveal_tag(ROOT, "refs/tags/v1")

    assert view.zoom_factor >= REVEAL_MIN_ZOOM
    assert view._detail_visible
    view.close()




def test_zoom_is_clamped(qt_app) -> None:
    view = make_view(qt_app)
    view.resetTransform()

    view.zoom_in()
    assert view.zoom_factor > 1.0

    for _ in range(50):
        view.zoom_in()
    assert MIN_ZOOM <= view.zoom_factor <= MAX_ZOOM + 1e-9

    for _ in range(300):
        view.zoom_out()
    assert MIN_ZOOM - 1e-9 <= view.zoom_factor <= MAX_ZOOM
    view.close()


def test_wheel_zoom_uses_the_same_limits(qt_app) -> None:
    view = make_view(qt_app)
    view.resetTransform()

    event = QWheelEvent(
        QPointF(300.0, 240.0),
        QPointF(300.0, 240.0),
        QPoint(0.0, 0.0),
        QPoint(0.0, 120.0),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    view.wheelEvent(event)

    assert view.zoom_factor > 1.0
    view.close()


def test_view_state_round_trip_restores_exact_position(qt_app) -> None:
    view = make_view(qt_app)
    assert view.restore_view_state(
        GraphViewState(zoom=0.7, center_x=48.0, center_y=24.0)
    )
    saved = view.view_state()
    assert saved is not None
    view.close()

    restored = make_view(qt_app)
    assert restored.restore_view_state(saved)
    current = restored.view_state()
    assert current is not None
    assert abs(current.zoom - saved.zoom) < 1e-9
    # Позиция восстанавливается субпиксельно, без округления полос прокрутки.
    assert abs(current.center_x - saved.center_x) < 1e-6
    assert abs(current.center_y - saved.center_y) < 1e-6
    restored.close()


def test_restore_view_state_keeps_legacy_zoom_without_center(qt_app) -> None:
    view = make_view(qt_app)
    center_before = view.mapToScene(view.viewport().rect().center())

    assert view.restore_view_state(GraphViewState(zoom=2.0))

    assert abs(view.zoom_factor - 2.0) < 1e-9
    # Центр вписанного графа не сдвигается: в старых настройках его не было.
    center_after = view.mapToScene(view.viewport().rect().center())
    assert abs(center_after.x() - center_before.x()) < 1e-6
    assert abs(center_after.y() - center_before.y()) < 1e-6
    view.close()


def test_restore_view_state_is_clamped_and_ignored_without_graph(qt_app) -> None:
    view = make_view(qt_app)

    assert view.restore_view_state(
        GraphViewState(zoom=100.0, center_x=100_000.0, center_y=-100_000.0)
    )
    clamped = view.view_state()
    assert clamped is not None
    assert clamped.zoom <= MAX_ZOOM + 1e-9
    # Сохранённое положение другого графа не уводит узлы из окна.
    visible = view.mapToScene(view.viewport().rect()).boundingRect()
    assert visible.intersects(view.scene().itemsBoundingRect())
    view.close()

    empty = GraphView()
    assert empty.view_state() is None
    assert not empty.restore_view_state(
        GraphViewState(zoom=1.0, center_x=0.0, center_y=0.0)
    )
    empty.close()


def make_narrow_layout() -> GraphLayout:
    return GraphLayout(
        nodes=tuple(
            GraphNode(commit_hash=h(f"narrow{i}"), x=0.0, y=i * 40.0, lane=0)
            for i in range(6)
        )
    )


def make_dense_layout() -> GraphLayout:
    return GraphLayout(
        nodes=tuple(
            GraphNode(
                commit_hash=h(f"dense{i}"),
                x=(i % 8) * 40.0,
                y=i * 40.0,
                lane=i % 8,
            )
            for i in range(12)
        )
    )


def show_view(
    layout: GraphLayout,
    size: tuple[int, int] = (640, 480),
    ref_labels: dict[str, tuple[RefLabel, ...]] | None = None,
) -> GraphView:
    view = GraphView()
    view.resize(*size)
    view.set_graph(layout, ref_labels=ref_labels)
    view.show()
    QApplication.processEvents()
    return view


def send_wheel(view: GraphView, cursor: QPoint) -> None:
    event = QWheelEvent(
        QPointF(cursor),
        QPointF(view.viewport().mapToGlobal(cursor)),
        QPoint(),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(view.viewport(), event)


def wait_for_zoom_frame(view: GraphView) -> None:
    """Дожидается кадра, в который применяются накопленные события колеса."""
    deadline = time.monotonic() + 2.0
    while view._zoom_timer.isActive() and time.monotonic() < deadline:
        QTest.qWait(5)
    QApplication.processEvents()


def wheel_at(view: GraphView, cursor: QPoint, *, steps: int = 1) -> None:
    for _ in range(steps):
        send_wheel(view, cursor)
    # События колеса применяются одним кадром (см. ZOOM_COALESCE_MS), поэтому
    # дожидаемся окна слияния, иначе шаги останутся непримененными.
    wait_for_zoom_frame(view)


def test_wheel_zoom_keeps_the_point_under_the_cursor(qt_app) -> None:
    """При зуме точка графа под курсором не уезжает ни по горизонтали, ни по вертикали."""
    view = show_view(make_dense_layout())
    for _ in range(5):
        view.zoom_in()
    qt_app.processEvents()

    content = view.scene().itemsBoundingRect()
    visible = view.mapToScene(view.viewport().rect()).boundingRect()
    assert content.width() > visible.width()
    assert content.height() > visible.height()

    cursor = view.mapFromScene(QPointF(120.0, 200.0))
    assert view.viewport().rect().contains(cursor)
    for _ in range(5):
        anchor = view.mapToScene(cursor)
        wheel_at(view, cursor)
        moved = view.mapFromScene(anchor)
        assert abs(moved.x() - cursor.x()) <= 1
        assert abs(moved.y() - cursor.y()) <= 1
    view.close()


def test_wheel_zoom_keeps_the_cursor_anchor_at_max_zoom(qt_app) -> None:
    """Даже на максимальном масштабе у крайней дорожки точка под курсором стоит на месте."""
    view = show_view(make_dense_layout())
    cursor = view.mapFromScene(QPointF(280.0, 280.0))
    assert view.viewport().rect().contains(cursor)

    anchor = view.mapToScene(cursor)
    wheel_at(view, cursor, steps=25)
    assert view.zoom_factor >= MAX_ZOOM - 1e-9

    moved = view.mapFromScene(anchor)
    assert abs(moved.x() - cursor.x()) <= 1
    assert abs(moved.y() - cursor.y()) <= 1
    view.close()


def test_fit_graph_action_puts_all_nodes_into_viewport(qt_app) -> None:
    view = make_view(qt_app)
    view.resetTransform()

    view.fit_graph_action.trigger()

    assert MIN_ZOOM <= view.zoom_factor <= MAX_ZOOM + 1e-9
    for node in make_layout().nodes:
        point = view.mapFromScene(QPointF(node.x, node.y))
        assert view.viewport().rect().contains(point)
    view.close()


def test_refs_fallback_marks_current_branch_and_skips_remote_head(qt_app) -> None:
    node = GraphNode(
        commit_hash=ROOT,
        x=0.0,
        y=0.0,
        lane=0,
        refs=(
            "HEAD",
            "refs/heads/main",
            "refs/remotes/origin/main",
            "refs/remotes/origin/HEAD",
            "refs/tags/v1",
            "refs/tags/v2",
        ),
    )
    view = GraphView()
    view.resize(400, 300)

    view.set_graph(GraphLayout(nodes=(node,)))

    texts = [
        item.label.text
        for item in view.scene().items()
        if hasattr(item, "label")
    ]
    assert "HEAD → main" in texts
    assert "origin/main" in texts
    assert "origin/HEAD" not in texts
    assert "v1 (tag)" in texts
    assert "v2 (tag)" in texts
    view.close()


def _empty_point(view: GraphView) -> QPoint:
    """Точка окна, где нет ни узла, ни метки ref."""
    rect = view.viewport().rect()
    for y in range(rect.top() + 4, rect.bottom(), 16):
        for x in range(rect.left() + 4, rect.right(), 16):
            point = QPoint(x, y)
            scene_point = view.mapToScene(point)
            if (view._node_at(point) is None and view._ref_at(point) is None
                    and view._edge_picker.pick(scene_point.x(),scene_point.y(),
                                               5.0/view.zoom_factor) is None):
                return point
    raise AssertionError("в окне графа нет пустой точки")


def test_dragging_empty_space_pans_view(qt_app) -> None:
    view = make_view(qt_app)
    view.scale(4.0, 4.0)
    view.centerOn(view.scene().itemsBoundingRect().center())
    qt_app.processEvents()

    horizontal_before = view.horizontalScrollBar().value()
    vertical_before = view.verticalScrollBar().value()
    start = view.viewport().rect().topLeft() + QPoint(20, 20)
    end = start + QPoint(60, 40)

    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(view.viewport(), end)
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=end)

    assert (
        view.horizontalScrollBar().value() != horizontal_before
        or view.verticalScrollBar().value() != vertical_before
    )
    view.close()


def test_dragging_empty_space_keeps_selected_commit(qt_app) -> None:
    view = make_view(qt_app)
    view.select_commit(MERGE, emit_signal=True)
    start = _empty_point(view)
    end = start + QPoint(50, 30)
    horizontal_before = view.horizontalScrollBar().value()
    vertical_before = view.verticalScrollBar().value()

    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(view.viewport(), end)
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=end)

    assert (
        view.horizontalScrollBar().value() != horizontal_before
        or view.verticalScrollBar().value() != vertical_before
    )
    assert view.selected_commit_hash == MERGE, "панорамирование не снимает выбор"
    view.close()


def test_click_on_empty_space_still_clears_selection(qt_app) -> None:
    view = make_view(qt_app)
    view.select_commit(MERGE, emit_signal=True)

    QTest.mouseClick(
        view.viewport(), Qt.MouseButton.LeftButton, pos=_empty_point(view)
    )

    assert view.selected_commit_hash is None
    view.close()


def test_scrollbars_are_hidden(qt_app) -> None:
    view = make_view(qt_app)

    assert (
        view.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )
    assert view.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert not view.horizontalScrollBar().isVisible()
    assert not view.verticalScrollBar().isVisible()
    view.close()


def _graph_rect(view: GraphView) -> QRectF:
    """Границы узлов графа без подписей ref."""
    rect = QRectF()
    for item in view.scene().items():
        if getattr(item, "commit_hash", None) is not None:
            rect = rect.united(item.sceneBoundingRect())
    return rect


def _assert_graph_in_view(view: GraphView) -> None:
    """Граф занимает заметную часть окна (или виден целиком, если он меньше)."""
    visible = view.mapToScene(view.viewport().rect()).boundingRect()
    graph = _graph_rect(view)
    assert visible.intersects(graph)
    overlap = visible.intersected(graph)
    assert (
        overlap.width()
        >= min(graph.width(), visible.width() * MIN_VISIBLE_SHARE) - 1.0
    )
    assert (
        overlap.height()
        >= min(graph.height(), visible.height() * MIN_VISIBLE_SHARE) - 1.0
    )


def test_graph_can_be_panned_when_it_fits_the_viewport(qt_app) -> None:
    """Граф, вписанный в окно, всё равно можно двигать мышью в обе стороны."""
    view = make_view(qt_app)
    assert view.mapToScene(view.viewport().rect()).boundingRect().contains(
        view.scene().itemsBoundingRect()
    )

    center = view.viewport().rect().center()
    before = view.mapToScene(center)
    start = view.viewport().rect().topLeft() + QPoint(20, 20)

    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    assert view.viewport().cursor().shape() == Qt.CursorShape.ClosedHandCursor
    QTest.mouseMove(view.viewport(), start + QPoint(-70, -50))
    QTest.mouseRelease(
        view.viewport(), Qt.MouseButton.LeftButton, pos=start + QPoint(-70, -50)
    )

    after = view.mapToScene(center)
    assert after.x() > before.x()
    assert after.y() > before.y()
    assert view.viewport().cursor().shape() == Qt.CursorShape.OpenHandCursor
    _assert_graph_in_view(view)
    view.close()


def test_dragging_from_a_node_pans_and_keeps_the_click_selection(qt_app) -> None:
    view = make_view(qt_app)
    node_point = view.mapFromScene(QPointF(0.0, 0.0))
    center = view.viewport().rect().center()
    before = view.mapToScene(center)

    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=node_point)
    QTest.mouseMove(view.viewport(), node_point + QPoint(60, 40))
    QTest.mouseRelease(
        view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=node_point + QPoint(60, 40),
    )

    assert view.selected_commit_hash == MERGE
    after = view.mapToScene(center)
    assert after.x() < before.x()
    assert after.y() < before.y()
    node_item = next(
        item
        for item in view.scene().items()
        if getattr(item, "commit_hash", None) == MERGE
    )
    assert node_item.pos() == QPointF(0.0, 0.0)
    view.close()


def _drag(view: GraphView, offset: QPoint) -> None:
    start = view.viewport().rect().center()
    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(view.viewport(), start + offset)
    QTest.mouseRelease(
        view.viewport(), Qt.MouseButton.LeftButton, pos=start + offset
    )


def test_panning_works_at_every_zoom_level(qt_app) -> None:
    view = make_view(qt_app)

    def pan_is_available() -> bool:
        center = view.viewport().rect().center()
        before = view.mapToScene(center)
        _drag(view, QPoint(-40, -30))
        return view.mapToScene(center) != before

    assert pan_is_available()

    for _ in range(12):
        view.zoom_out()
    assert pan_is_available()

    for _ in range(30):
        view.zoom_in()
    assert pan_is_available()
    view.close()


def test_dragging_far_keeps_the_graph_in_view(qt_app) -> None:
    view = make_view(qt_app)

    for offset in (QPoint(400, 300), QPoint(-800, -600), QPoint(400, 300)):
        _drag(view, offset)
        _assert_graph_in_view(view)
    view.close()


def test_dragging_a_large_graph_stops_at_the_boundary(qt_app) -> None:
    view = make_view(qt_app)
    view.resetTransform()
    view.scale(6.0, 6.0)
    view.centerOn(view.scene().itemsBoundingRect().center())
    qt_app.processEvents()

    content = view.scene().itemsBoundingRect()
    visible = view.mapToScene(view.viewport().rect()).boundingRect()
    assert content.width() > visible.width()
    assert content.height() > visible.height()

    _drag(view, QPoint(2000, 2000))
    _assert_graph_in_view(view)
    at_boundary = view.mapToScene(view.viewport().rect().center())

    _drag(view, QPoint(2000, 2000))
    _assert_graph_in_view(view)
    after = view.mapToScene(view.viewport().rect().center())
    assert abs(after.x() - at_boundary.x()) < 0.01
    assert abs(after.y() - at_boundary.y()) < 0.01
    view.close()


def test_resizing_the_view_keeps_the_visible_center(qt_app) -> None:
    view = make_view(qt_app)
    before = view.mapToScene(view.viewport().rect().center())

    view.resize(900, 620)
    qt_app.processEvents()

    after = view.mapToScene(view.viewport().rect().center())
    assert abs(after.x() - before.x()) < 1.0
    assert abs(after.y() - before.y()) < 1.0
    view.close()


def test_zoom_does_not_recenter_a_narrow_graph(qt_app) -> None:
    """Узкий граф зумится под курсором, а не притягивается к центру окна."""
    view = show_view(make_narrow_layout())
    cursor = view.mapFromScene(QPointF(0.0, 80.0))
    assert view.viewport().rect().contains(cursor)
    anchor = view.mapToScene(cursor)

    wheel_at(view, cursor, steps=5)

    moved = view.mapFromScene(anchor)
    assert abs(moved.x() - cursor.x()) <= 1
    assert abs(moved.y() - cursor.y()) <= 1
    view.close()


def test_wheel_zoom_off_the_graph_keeps_it_in_view(qt_app) -> None:
    """Если курсор вне графа, якорить нечего, но граф не должен уйти из окна."""
    view = show_view(make_narrow_layout())
    cursor = QPoint(20, 20)
    assert not _graph_rect(view).contains(view.mapToScene(cursor))

    wheel_at(view, cursor, steps=8)

    _assert_graph_in_view(view)
    view.close()


def test_panning_stays_available_after_zooming_the_graph(qt_app) -> None:
    """После зума под курсором граф по-прежнему можно двигать в обе стороны."""
    view = show_view(make_narrow_layout())
    cursor = view.mapFromScene(QPointF(0.0, 80.0))
    wheel_at(view, cursor, steps=5)

    center = view.viewport().rect().center()
    start = view.mapToScene(center).x()
    _drag(view, QPoint(-80, 0))
    left = view.mapToScene(center).x()
    _drag(view, QPoint(80, 0))
    right = view.mapToScene(center).x()

    assert left > start
    assert right < left
    _assert_graph_in_view(view)
    view.close()


def test_zoom_after_a_horizontal_pan_keeps_the_cursor_anchor(qt_app) -> None:
    view = show_view(make_dense_layout())
    for _ in range(5):
        view.zoom_in()
    _drag(view, QPoint(-200, 0))

    cursor = view.mapFromScene(QPointF(280.0, 280.0))
    assert view.viewport().rect().contains(cursor)
    anchor = view.mapToScene(cursor)
    wheel_at(view, cursor)

    moved = view.mapFromScene(anchor)
    assert abs(moved.x() - cursor.x()) <= 1
    assert abs(moved.y() - cursor.y()) <= 1
    _assert_graph_in_view(view)
    view.close()


def test_view_already_outside_the_pan_limits_is_not_pulled_back(qt_app) -> None:
    """Зум у края графа может оставить окно за пределами перетаскивания.

    Возвращать его скачком нельзя: разрешено только не уходить дальше.
    """
    view = show_view(make_dense_layout())
    graph = _graph_rect(view)
    scale = view.zoom_factor
    viewport = view.viewport().rect()
    _, high = view._clamp_bounds(
        graph.left(), graph.right(), viewport.width() / scale
    )
    outside = QPointF(high + 100.0, graph.center().y())

    assert view._clamp_view_origin(outside).x() < outside.x()
    assert view._clamp_view_origin(outside, current=outside) == outside
    view.close()


def make_long_label_refs() -> dict[str, tuple[RefLabel, ...]]:
    return {
        h("narrow0"): (
            RefLabel(
                name="feature/very-long-branch-name-that-does-not-fit",
                full_name=(
                    "refs/heads/feature/very-long-branch-name-that-does-not-fit"
                ),
                kind=RefKind.LOCAL_BRANCH,
                is_current=True,
            ),
        ),
    }


def test_zoom_over_a_ref_label_keeps_the_label_under_the_cursor(qt_app) -> None:
    """Подпись ref — часть видимого графа, зум и над ней идёт под курсором."""
    view = show_view(make_narrow_layout(), ref_labels=make_long_label_refs())
    label_item = next(
        item for item in view.scene().items() if hasattr(item, "label")
    )
    cursor = view.mapFromScene(label_item.sceneBoundingRect().center())
    assert view.viewport().rect().contains(cursor)
    anchor = view.mapToScene(cursor)

    wheel_at(view, cursor, steps=3)

    moved = view.mapFromScene(anchor)
    assert abs(moved.x() - cursor.x()) <= 1
    assert abs(moved.y() - cursor.y()) <= 1
    view.close()


def test_long_ref_labels_do_not_push_the_graph_out_of_view(qt_app) -> None:
    """Длинные подписи не дают утащить сами коммиты за край окна."""
    view = show_view(make_narrow_layout(), ref_labels=make_long_label_refs())
    content = view.scene().itemsBoundingRect()
    graph = _graph_rect(view)
    assert content.width() > graph.width() * 1.5

    wheel_at(view, QPoint(80, 120), steps=12)
    _assert_graph_in_view(view)

    for offset in (QPoint(3000, 0), QPoint(-6000, 0)):
        _drag(view, offset)
        _assert_graph_in_view(view)
    view.close()


def test_large_graph_builds_incrementally_and_keeps_gui_responsive(qt_app) -> None:
    """Большая сцена строится порциями: event loop успевает обслуживать таймеры."""
    count = 2500
    nodes = tuple(
        GraphNode(commit_hash=f"{i:040x}", x=0.0, y=i * 40.0, lane=0)
        for i in range(count)
    )
    edges = tuple(
        GraphEdge(
            child_hash=f"{i:040x}",
            parent_hash=f"{i + 1:040x}",
            points=((0.0, i * 40.0), (0.0, (i + 1) * 40.0)),
        )
        for i in range(count - 1)
    )
    layout = GraphLayout(nodes=nodes, edges=edges)

    view = GraphView()
    view.resize(640, 480)
    view.show()

    ticks: list[float] = []
    heartbeat = QTimer()
    heartbeat.setInterval(10)
    heartbeat.timeout.connect(lambda: ticks.append(time.perf_counter()))
    heartbeat.start()

    ready: list[bool] = []
    view.graph_ready.connect(lambda: ready.append(True))
    view.set_graph(layout, fit=False)

    # set_graph вернулся до завершения сборки; выбор и положение запоминаются
    # до появления узлов и применяются после завершения.
    assert view.is_building
    assert not view.select_commit(nodes[-1].commit_hash)
    assert not view.restore_view_state(
        GraphViewState(zoom=0.5, center_x=0.0, center_y=100.0)
    )

    deadline = time.monotonic() + 10.0
    while not ready and time.monotonic() < deadline:
        qt_app.processEvents()
        time.sleep(0.001)
    heartbeat.stop()

    assert ready, "graph_ready не был испущен"
    assert not view.is_building
    assert view.commit_count == count
    assert view.edge_count == count - 1
    assert view.selected_commit_hash == nodes[-1].commit_hash
    assert abs(view.zoom_factor - 0.5) < 1e-9
    # Пока сцена строилась, таймер успел сработать несколько раз, а самый
    # длинный разрыв остался заметно меньше секунды.
    assert len(ticks) >= 3
    assert max(
        (later - earlier for earlier, later in zip(ticks, ticks[1:])),
        default=0.0,
    ) < 0.5
    view.close()


def test_large_balanced_layout_renders_signed_lanes_in_both_modes(qt_app) -> None:
    from git_visualizer.application.services.graph_service import GraphService

    def commit(label, *parents):
        return replace(make_commit(label), parent_hashes=tuple(h(p) for p in parents))

    count = 1500
    commits = (commit("head", "base", f"m{count-1:05d}", "side"),
               commit("side", "base"),
               *(commit(f"m{i:05d}", "base", f"m{i-1:05d}" if i else "topic")
                 for i in reversed(range(count))),
               commit("topic", "base"), commit("base"))
    layout = GraphService().build_layout(commits)
    assert {node.lane for node in layout.nodes} == {-1, 0, 1}
    view = GraphView()
    view.resize(640, 480)
    view.show()
    try:
        view.set_graph(layout, commits=commits)
        assert view.is_building
        deadline = time.monotonic() + 10
        while view.is_building and time.monotonic() < deadline:
            qt_app.processEvents()
            time.sleep(0.001)
        assert not view.is_building
        assert view.commit_count == len(commits)
        assert view.edge_count == len(layout.edges)
        view.fit_graph()
        qt_app.processEvents()
        assert view._overview_active and view._overview_item.isVisible()
        assert not view.viewport().grab().isNull()
        left = next(node for node in layout.nodes if node.lane < 0)
        assert view.center_on_commit(left.commit_hash, ensure_visible=True)
        qt_app.processEvents()
        assert view._detail_visible
        point = view.mapFromScene(QPointF(left.x, left.y))
        assert view.viewport().rect().contains(point)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        assert view.selected_commit_hash == left.commit_hash
        assert not view.grab().isNull()
    finally:
        view.close()


def zoom_out_to_overview(view: GraphView) -> None:
    """Отдаляет граф до обзорного режима."""
    for _ in range(64):
        if view.zoom_factor < OVERVIEW_MAX_ZOOM:
            return
        view.zoom_out()
    raise AssertionError("граф не перешёл в обзорный режим")


def test_overview_mode_replaces_detail_items_at_low_zoom(qt_app) -> None:
    """При сильном отдалении в кадре один обзорный элемент вместо тысяч."""
    view = show_view(make_narrow_layout())
    assert view.zoom_factor >= OVERVIEW_MAX_ZOOM

    zoom_out_to_overview(view)
    qt_app.processEvents()

    assert not any(item.isVisible() for item in view._node_items.values())
    assert not any(item.isVisible() for item in view._edge_items)
    assert view._overview_item is not None
    assert view._overview_item.isVisible()
    visible = view.mapToScene(view.viewport().rect()).boundingRect()
    assert len(view.scene().items(visible)) == 1
    assert view.commit_count == 6
    view.close()


def test_overview_mode_returns_to_detail_when_zooming_in(qt_app) -> None:
    view = show_view(make_narrow_layout())
    zoom_out_to_overview(view)
    assert view._overview_item is not None
    assert view._overview_item.isVisible()

    while view.zoom_factor < OVERVIEW_MAX_ZOOM * 2:
        view.zoom_in()
    qt_app.processEvents()

    assert view._detail_visible
    assert not view._overview_item.isVisible()
    assert all(item.isVisible() for item in view._node_items.values())
    view.close()


def test_overview_mode_has_hysteresis_at_the_threshold(qt_app) -> None:
    """У самого порога шаг зума не переключает режим туда-обратно."""
    view = show_view(make_narrow_layout())
    zoom_out_to_overview(view)
    assert view._overview_active
    entry_zoom = view.zoom_factor

    view.zoom_in()
    qt_app.processEvents()

    assert view.zoom_factor > entry_zoom
    assert view.zoom_factor < OVERVIEW_EXIT_ZOOM
    assert view._overview_active

    while view.zoom_factor < OVERVIEW_EXIT_ZOOM:
        view.zoom_in()
    qt_app.processEvents()

    assert not view._overview_active
    view.close()


def test_overview_mode_draws_the_graph(qt_app) -> None:
    """Обзорный режим не просто скрывает элементы, а рисует весь граф."""
    view = show_view(make_narrow_layout())
    zoom_out_to_overview(view)
    qt_app.processEvents()

    image = view.viewport().grab().toImage()
    background = QColor("#f8fafc")
    painted = any(
        image.pixelColor(x, y) != background
        for x in range(0, image.width(), 2)
        for y in range(0, image.height(), 2)
    )
    assert painted
    view.close()


def test_click_in_overview_mode_selects_nearest_commit(qt_app) -> None:
    view = show_view(make_narrow_layout())
    zoom_out_to_overview(view)
    qt_app.processEvents()
    received: list[str] = []
    view.commit_selected.connect(received.append)

    target = h("narrow3")
    point = view.mapFromScene(QPointF(0.0, 3 * 40.0))
    assert view.viewport().rect().contains(point)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)

    assert view.selected_commit_hash == target
    assert received == [target]

    # Клик в стороне от полосы графа снимает выбор и не выбирает случайный узел.
    QTest.mouseClick(
        view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=view.viewport().rect().topLeft() + QPoint(6, 6),
    )
    assert view.selected_commit_hash is None
    view.close()


def test_selection_survives_switching_to_overview(qt_app) -> None:
    view = show_view(make_narrow_layout())
    target = h("narrow2")
    assert view.select_commit(target)

    zoom_out_to_overview(view)
    qt_app.processEvents()

    assert view.selected_commit_hash == target
    assert view._overview_item is not None
    assert view._overview_item._selection_position == QPointF(0.0, 2 * 40.0)
    view.close()


def test_selection_survives_overview_round_trip(qt_app) -> None:
    """Выделение остаётся и после возврата из обзорного режима."""
    view = show_view(make_narrow_layout())
    target = h("narrow2")
    assert view.select_commit(target, emit_signal=True)

    zoom_out_to_overview(view)
    qt_app.processEvents()
    assert view.selected_commit_hash == target

    while view._overview_active:
        view.zoom_in()
    qt_app.processEvents()

    assert view.selected_commit_hash == target
    assert view._node_items[target].isSelected()
    assert view.scene().selectedItems() == [view._node_items[target]]
    view.close()


def test_ref_label_fill_is_not_taken_from_the_node_color(qt_app) -> None:
    """Заливка подписи не перекрашивается цветом узла — текст остаётся читаемым.

    Регрессия: при ``DontSavePainterState`` кисть предыдущего элемента попадала
    в следующий, и ``drawPath`` заливал «таблетку» цветом дорожки поверх белой
    заливки — тёмное имя ветки сливалось с фоном.
    """
    view = make_view(qt_app)
    image = view.viewport().grab().toImage()

    checked = 0
    for item in view._label_items:
        rect = item.boundingRect()
        point = view.mapFromScene(
            item.mapToScene(QPointF(3.0, rect.height() / 2.0))
        )
        assert view.viewport().rect().contains(point)
        sampled = image.pixelColor(point).name()
        assert sampled == item._fill.color().name(), item.label.text
        if not item.label.is_current and not item.label.is_tag:
            assert sampled != view._lane_color(item.parentItem().node.lane).name(), item.label.text
        if item.label.is_tag:
            # Тег сохраняет собственную форму/(tag), цвет согласован с обзорной меткой.
            assert sampled == view._lane_color(item.parentItem().node.lane).lighter(168).name(), item.label.text
        checked += 1
    assert checked >= 4
    view.close()


def test_ref_labels_are_hidden_below_readable_zoom(qt_app) -> None:
    """Неразборчивые подписи не тратят кадр на отрисовку текста."""
    view = show_view(make_narrow_layout(), ref_labels=make_long_label_refs())
    label = next(item for item in view.scene().items() if hasattr(item, "label"))
    assert label.isVisible()

    while view.zoom_factor >= LABEL_MIN_ZOOM:
        view.zoom_out()
    qt_app.processEvents()

    assert view.zoom_factor >= OVERVIEW_MAX_ZOOM
    assert view._detail_visible
    assert not label.isVisible()

    while view.zoom_factor < LABEL_MIN_ZOOM:
        view.zoom_in()
    qt_app.processEvents()

    assert label.isVisible()
    view.close()


def test_wheel_events_are_coalesced_into_one_frame(qt_app) -> None:
    """Несколько событий колеса подряд применяются одним кадром."""
    view = show_view(make_dense_layout())
    view.resetTransform()
    cursor = view.viewport().rect().center()

    for _ in range(3):
        send_wheel(view, cursor)

    # Первое событие применяется сразу, остальные копятся до конца окна.
    assert abs(view.zoom_factor - ZOOM_STEP) < 1e-9
    wait_for_zoom_frame(view)

    assert abs(view.zoom_factor - ZOOM_STEP**3) < 1e-6
    view.close()


def test_scene_rect_is_not_shrunk_by_zoom(qt_app) -> None:
    """Запас сцены вокруг графа только растёт: setSceneRect стоит кадр."""
    view = show_view(make_narrow_layout())
    before = view.scene().sceneRect()

    view.zoom_in()
    view._update_scene_rect()

    assert view.scene().sceneRect().contains(before)
    view.close()


# --- контекстное меню сравнения A/B (FR-DIFF-09) ---


def menu_actions(view: GraphView, commit_hash: str):
    menu = view.build_commit_menu(commit_hash)
    return {action.text(): action for action in menu.actions()}


def test_compare_menu_requires_a_point_and_rejects_self_comparison(qt_app) -> None:
    view = GraphView()
    view.set_graph(make_layout())
    try:
        actions = menu_actions(view, MERGE)
        assert actions["Сравнить с A"].isEnabled() is False, "A ещё не выбрана"

        view.set_compare_base(MERGE)
        actions = menu_actions(view, MERGE)
        assert actions["Сравнить с A"].isEnabled() is False, "нельзя сравнить A с A"
        assert "точка A" in actions["Сравнить с A"].toolTip()

        actions = menu_actions(view, FEATURE)
        assert actions["Сравнить с A"].isEnabled() is True
        assert actions["Выбрать как A"].isEnabled() is True
    finally:
        view.close()


def test_compare_menu_actions_emit_commit_hash(qt_app) -> None:
    view = GraphView()
    view.set_graph(make_layout())
    chosen: list[str] = []
    compared: list[str] = []
    view.compare_base_requested.connect(chosen.append)
    view.compare_with_base_requested.connect(compared.append)
    try:
        actions = menu_actions(view, MERGE)
        actions["Выбрать как A"].trigger()
        view.set_compare_base(MERGE)
        actions = menu_actions(view, FEATURE)
        actions["Сравнить с A"].trigger()

        assert chosen == [MERGE]
        assert compared == [FEATURE]
    finally:
        view.close()


def test_clear_drops_compare_point(qt_app) -> None:
    view = GraphView()
    view.set_graph(make_layout())
    view.set_compare_base(MERGE)

    view.clear()

    assert view.compare_base_hash is None


def test_compare_base_has_separate_persistent_highlight(qt_app) -> None:
    """Метка A — отдельный экранный значок, не заменяющий выбор."""
    view = GraphView()
    view.set_graph(make_layout())
    try:
        assert view.select_commit(FEATURE)
        view.set_compare_base(MERGE)

        merge_item = view._node_items[MERGE]
        feature_item = view._node_items[FEATURE]
        assert merge_item.is_compare_base
        assert not merge_item.isSelected(), "метка A не заменяет обычный выбор"
        assert feature_item.isSelected()
        assert not feature_item.is_compare_base
        view.center_on_commit(MERGE)
        placement = view._compare_badge_geometry()
        assert placement is not None
        rect,side,_ = placement
        assert min(rect.width(),rect.height()) == COMPARE_BADGE_SIZE
        assert not rect.contains(view.mapFromScene(merge_item.scenePos()))

        # Один узел может быть выделен обоими способами одновременно.
        assert view.select_commit(MERGE)
        assert merge_item.isSelected()
        assert merge_item.is_compare_base

        # Refresh/догрузка истории пересоздают элементы, но не снимают метку.
        view.set_graph(make_layout())
        assert view._node_items[MERGE].is_compare_base
        assert not view._node_items[FEATURE].is_compare_base

        view.set_compare_base(None)
        assert not any(
            item.is_compare_base for item in view._node_items.values()
        )
    finally:
        view.close()


def test_compare_base_marker_survives_overview_mode(qt_app) -> None:
    view = show_view(make_narrow_layout())
    target = h("narrow3")
    view.set_compare_base(target)
    zoom_out_to_overview(view)
    qt_app.processEvents()

    assert view._overview_item is not None
    assert view._node_items[target].is_compare_base
    assert view._node_items[target].scenePos() == QPointF(0.0, 3 * 40.0)

    while view._overview_active:
        view.zoom_in()
    qt_app.processEvents()

    assert view._node_items[target].is_compare_base
    view.close()


def test_context_menu_event_uses_node_under_cursor(qt_app, monkeypatch) -> None:
    view = show_view(make_layout())
    calls: list[tuple[str, object]] = []

    class FakeMenu:
        def exec(self, position) -> None:
            calls.append(("exec", position))

        def deleteLater(self) -> None:
            calls.append(("delete", None))

    def fake_build(commit_hash: str):
        calls.append(("menu", commit_hash))
        return FakeMenu()

    monkeypatch.setattr(view, "build_commit_menu", fake_build)
    try:
        point = view.mapFromScene(QPointF(0.0, 0.0))
        event = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse,
            point,
            view.mapToGlobal(point),
        )

        view.contextMenuEvent(event)

        assert calls[0] == ("menu", MERGE)
        assert calls[1][0] == "exec"
        assert calls[2] == ("delete", None)
    finally:
        view.close()
