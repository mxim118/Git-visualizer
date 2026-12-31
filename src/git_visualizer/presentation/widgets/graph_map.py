"""A small cached rendering of the loaded topology, not a second Git query/scene."""
from git_visualizer.localization import tr
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QFrame
from git_visualizer.presentation.theme import colors


class GraphMap(QFrame):
    def __init__(self, view):
        super().__init__(view)
        self.setObjectName("mini_map")
        self.setAccessibleName(tr('Мини-карта истории'))
        self.setToolTip(tr('Область просмотра. Нажмите, чтобы переместить граф.'))
        self.setFixedSize(136, 88)
        self.view = view
        self.cached = None
        self.mapping = QTransform()
        self.hide()

    def scrolled(self, _value):
        self.update()

    def rebuild(self):
        r = self.view._graph_rect
        if r.isEmpty():
            self.cached = None
            self.hide()
            return
        self.cached = QPixmap(self.size())
        self.cached.fill(Qt.GlobalColor.transparent)
        inside = QRectF(self.rect()).adjusted(9, 8, -9, -8)
        # Scale the axes independently: even a very tall, narrow log has readable lanes.
        self.mapping = QTransform()
        self.mapping.translate(inside.left(), inside.top())
        self.mapping.scale(inside.width()/max(1, r.width()), inside.height()/max(1, r.height()))
        self.mapping.translate(-r.left(), -r.top())
        painter = QPainter(self.cached)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setWorldTransform(self.mapping)
        for lane, path in self.view._overview_edges.items():
            pen = QPen(self.view._lane_color(lane), 1.2)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawPath(path)
        # Edges alone omit single, disconnected commits.
        for lane, points in self.view._overview_nodes.items():
            pen = QPen(self.view._lane_color(lane), 2)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawPoints(QPolygonF(points))
        painter.end()
        self.setVisible(self.view.viewport().width() >= 350 and self.view.viewport().height() >= 185)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.cached is None:
            return
        p = QPainter(self)
        p.drawPixmap(0, 0, self.cached)
        box = self.mapping.mapRect(self.view.mapToScene(self.view.viewport().rect()).boundingRect())
        box = box.intersected(QRectF(self.rect()).adjusted(4,4,-4,-4))
        if not box.isEmpty():
            box.setHeight(max(box.height(), 2))
            box.setWidth(max(box.width(), 2))
            c = QColor(colors()["accent"])
            p.setPen(QPen(c, 1.5))
            c.setAlpha(30)
            p.setBrush(c)
            p.drawRect(box)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.cached is not None:
            inverse, valid = self.mapping.inverted()
            if valid:
                self.view.centerOn(inverse.map(event.position()))
                self.view._clamp_view()
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)
