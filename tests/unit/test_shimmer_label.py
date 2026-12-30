"""Indeterminate loader has no background animation or fake progress state."""
from git_visualizer.presentation.widgets.shimmer_label import ShimmerLabel


def test_shimmer_timer_follows_visibility_and_actual_result(qt_app):
    label = ShimmerLabel()
    try:
        label.start_loading("Загрузка…","Читаем данные","Ждём ответ Git")
        assert label.text()=="Загрузка…" and label.loading and not label.animating
        label.show()
        qt_app.processEvents()
        assert label.animating
        label.hide()
        assert not label.animating and label.loading
        label.show()
        assert label.animating
        label.setText("Ошибка")
        assert label.text()=="Ошибка" and not label.loading and not label.animating
    finally:
        label.close()
