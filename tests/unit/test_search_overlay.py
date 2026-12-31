"""GUI-тесты немодального окна поиска коммитов (FR-HIST-09, ТЗ 39.1)."""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from git_visualizer.domain.models import Commit
from git_visualizer.presentation.search_texts import SEARCH_INITIAL_HINT
from git_visualizer.presentation.widgets.search_overlay import SearchOverlay

NOW = datetime(2024, 5, 6, 7, 8, tzinfo=timezone.utc)


def make_commit(
    label: str,
    *,
    subject: str = "Subject",
    body: str = "",
    author_name: str = "Test Author",
    refs: tuple[str, ...] = (),
) -> Commit:
    commit_hash = label.ljust(40, "0")
    return Commit(
        hash=commit_hash,
        short_hash=commit_hash[:7],
        parent_hashes=(),
        author_name=author_name,
        author_email="author@example.com",
        authored_at=NOW,
        committer_name=author_name,
        committer_email="author@example.com",
        committed_at=NOW,
        subject=subject,
        body=body,
        refs=refs,
    )


def test_initial_state_has_no_results_and_actions_disabled(qt_app) -> None:
    overlay = SearchOverlay()
    try:
        assert overlay.isHidden()
        overlay.show_overlay()

        assert not overlay.isHidden()
        assert overlay.query == ""
        assert overlay.result_count == 0
        assert overlay.search_button.isEnabled()
        assert not overlay.show_on_graph_button.isEnabled()
        assert overlay.load_more_button.isHidden()
        assert SEARCH_INITIAL_HINT in overlay.status_label.text()
    finally:
        overlay.close()


def test_search_button_emits_raw_query(qt_app) -> None:
    overlay = SearchOverlay()
    overlay.show_overlay()
    requests: list[str] = []
    overlay.search_requested.connect(requests.append)

    overlay.query_edit.setText("  Payment bug  ")
    overlay.search_button.click()
    overlay.query_edit.returnPressed.emit()

    assert requests == ["  Payment bug  ", "  Payment bug  "]
    overlay.close()


def test_results_show_hash_subject_author_date_refs_and_preview(qt_app) -> None:
    commit = make_commit(
        "a",
        subject="Fix payment bug",
        author_name="Ann Author",
        refs=("HEAD", "refs/heads/main"),
    )
    overlay = SearchOverlay()
    overlay.show_overlay()

    overlay.set_results((commit,), query="payment", has_more=False, append=False)

    assert overlay.result_count == 1
    item = overlay.results_tree.topLevelItem(0)
    assert item.text(0) == commit.short_hash
    assert item.text(1) == "Fix payment bug"
    assert item.text(2) == "Ann Author"
    assert "06.05.2024" in item.text(3)
    assert "main" in item.text(4)
    assert item.text(5) == "Fix payment bug"
    assert overlay.load_more_button.isHidden()
    assert "Найдено коммитов: 1" in overlay.status_label.text()
    overlay.close()


def test_preview_uses_first_body_line_with_the_match(qt_app) -> None:
    commit = make_commit(
        "b",
        subject="Unrelated subject",
        body="first line\n    PAYMENT retried twice\nlast line",
    )
    overlay = SearchOverlay()
    overlay.show_overlay()

    overlay.set_results((commit,), query="payment", has_more=False, append=False)

    assert overlay.results_tree.topLevelItem(0).text(5) == "    PAYMENT retried twice"
    overlay.close()


def test_next_page_is_appended_and_load_more_is_hidden_at_the_end(qt_app) -> None:
    first = make_commit("c", subject="page one")
    second = make_commit("d", subject="page two")
    overlay = SearchOverlay()
    overlay.show_overlay()
    overlay.set_results((first,), query="page", has_more=True, append=False)
    requests: list[bool] = []
    overlay.load_more_requested.connect(lambda: requests.append(True))

    assert not overlay.load_more_button.isHidden()
    assert overlay.load_more_button.isEnabled()
    overlay.load_more_button.click()
    assert requests == [True]

    overlay.set_loading_more(True)
    assert overlay.is_loading
    assert not overlay.load_more_button.isEnabled()
    assert "Загрузка следующих" in overlay.status_label.text()

    overlay.set_results((second,), query="page", has_more=False, append=True)

    assert overlay.result_count == 2
    assert overlay.results_tree.topLevelItemCount() == 2
    assert overlay.results_tree.topLevelItem(1).text(1) == "page two"
    assert overlay.load_more_button.isHidden()
    overlay.close()


def test_empty_result_state(qt_app) -> None:
    overlay = SearchOverlay()
    overlay.show_overlay()

    overlay.set_results((), query="missing", has_more=False, append=False)

    assert overlay.result_count == 0
    assert "ничего не найдено" in overlay.status_label.text()
    assert not overlay.show_on_graph_button.isEnabled()
    assert overlay.search_button.isEnabled()
    overlay.close()


def test_error_state_keeps_search_available(qt_app) -> None:
    overlay = SearchOverlay()
    overlay.show_overlay()

    overlay.set_error("Git не ответил")

    assert overlay.status_label.text() == "Git не ответил"
    from git_visualizer.presentation.theme import colors
    assert colors()["delete_text"] in overlay.status_label.styleSheet()
    assert overlay.search_button.isEnabled()
    overlay.close()


def test_show_on_graph_requires_selection_and_emits_hash(qt_app) -> None:
    commit = make_commit("e", subject="target")
    overlay = SearchOverlay()
    overlay.show_overlay()
    overlay.set_results((commit,), query="target", has_more=False, append=False)
    requested: list[str] = []
    overlay.show_on_graph_requested.connect(requested.append)

    assert not overlay.show_on_graph_button.isEnabled()
    overlay.show_on_graph_button.click()
    assert requested == []

    overlay.results_tree.setCurrentItem(overlay.results_tree.topLevelItem(0))
    assert overlay.selected_commit_hash == commit.hash
    assert overlay.show_on_graph_button.isEnabled()
    overlay.show_on_graph_button.click()

    assert requested == [commit.hash]
    overlay.close()


def test_hide_keeps_query_and_reopen_restores_it(qt_app) -> None:
    overlay = SearchOverlay()
    overlay.show_overlay()
    overlay.query_edit.setText("last query")
    overlay.set_results(
        (make_commit("f"),), query="last query", has_more=True, append=False
    )

    overlay.hide_overlay()
    assert overlay.isHidden()
    assert overlay.query == "last query"

    overlay.show_overlay()

    assert not overlay.isHidden()
    assert overlay.query == "last query"
    assert "восстановлен" in overlay.status_label.text()
    assert overlay.result_count == 0
    assert overlay.load_more_button.isHidden()
    overlay.close()


def test_reset_clears_query_and_results(qt_app) -> None:
    overlay = SearchOverlay()
    overlay.show_overlay()
    overlay.query_edit.setText("old query")
    overlay.set_results(
        (make_commit("g"),), query="old query", has_more=False, append=False
    )

    overlay.reset()

    assert overlay.isHidden()
    assert overlay.query == ""
    assert overlay.result_count == 0
    assert SEARCH_INITIAL_HINT in overlay.status_label.text()
    overlay.close()


def test_escape_closes_overlay_but_keeps_query(qt_app) -> None:
    overlay = SearchOverlay()
    overlay.show_overlay()
    overlay.query_edit.setText("keep me")

    QTest.keyClick(overlay.query_edit, Qt.Key.Key_Escape)
    qt_app.processEvents()

    assert overlay.isHidden()
    assert overlay.query == "keep me"
    overlay.close()


def test_close_button_hides_overlay(qt_app) -> None:
    overlay = SearchOverlay()
    overlay.show_overlay()

    overlay.close_button.click()
    qt_app.processEvents()

    assert overlay.isHidden()
    overlay.close()


def test_revealing_state_blocks_actions(qt_app) -> None:
    commit = make_commit("h")
    overlay = SearchOverlay()
    overlay.show_overlay()
    overlay.set_results((commit,), query="x", has_more=True, append=False)
    overlay.results_tree.setCurrentItem(overlay.results_tree.topLevelItem(0))

    overlay.set_revealing()

    assert overlay.is_revealing
    assert not overlay.search_button.isEnabled()
    assert not overlay.show_on_graph_button.isEnabled()
    assert not overlay.load_more_button.isEnabled()
    assert "Показ коммита" in overlay.status_label.text()
    overlay.close()
