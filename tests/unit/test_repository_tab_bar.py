"""Mouse-wheel button closing uses the existing close request, never selection."""

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from git_visualizer.presentation.widgets.repository_tab_bar import RepositoryTabBar


def test_middle_click_closes_only_the_pressed_repository_tab(qt_app):
    host = QWidget()
    host.resize(760,100)
    bar = RepositoryTabBar(host)
    bar.resize(730,38)
    bar.addTab("Alpha")
    bar.addTab("Beta")
    bar.setCurrentIndex(0)
    closed = []
    bar.tabCloseRequested.connect(closed.append)
    host.show()
    qt_app.processEvents()
    try:
        first = bar.tabRect(0).center()
        second = bar.tabRect(1).center()
        empty = QPoint(700,20)
        assert bar.tabAt(empty) == -1
        QTest.mouseClick(bar,Qt.MouseButton.MiddleButton,pos=empty)
        assert closed == []
        QTest.mouseClick(bar,Qt.MouseButton.MiddleButton,pos=second)
        assert closed == [1] and bar.currentIndex() == 0
        QTest.mouseClick(bar,Qt.MouseButton.MiddleButton,pos=first)
        assert closed == [1,0]
        QTest.mousePress(bar,Qt.MouseButton.MiddleButton,pos=first)
        QTest.mouseRelease(bar,Qt.MouseButton.MiddleButton,pos=second)
        assert closed == [1,0]
        # Removing a tab between press and release must not close its neighbour.
        QTest.mousePress(bar,Qt.MouseButton.MiddleButton,pos=first)
        bar.removeTab(0)
        QTest.mouseRelease(bar,Qt.MouseButton.MiddleButton,pos=bar.tabRect(0).center())
        assert closed == [1,0]
    finally:
        host.close()
