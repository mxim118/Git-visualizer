"""Unit-тесты overlay истории файла и исторического diff (FR-HIST-10)."""

from datetime import datetime, timezone

from git_visualizer.application.services.history_service import FileHistoryPage
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import Commit, Diff, FileChange, FileHistoryEntry
from git_visualizer.presentation.file_history_texts import (
    EMPTY_HISTORY_TEXT,
    MERGE_CHANGE_TEXT,
)
from git_visualizer.presentation.widgets.diff_overlay import (
    DiffOverlay,
    file_history_diff_base_text,
    file_history_diff_title,
)
from git_visualizer.presentation.widgets.file_history_overlay import (
    FileHistoryOverlay,
)

NOW = datetime(2024, 1, 2, 3, 4, tzinfo=timezone.utc)
START = "a1b2c3d" + "0" * 33
H1 = "1" * 40
H2 = "2" * 40


def make_commit(commit_hash: str, subject: str, *, parents=()) -> Commit:
    return Commit(
        hash=commit_hash,
        short_hash=commit_hash[:7],
        parent_hashes=parents,
        author_name="Автор",
        author_email="author@example.com",
        authored_at=NOW,
        committer_name="Committer",
        committer_email="committer@example.com",
        committed_at=NOW,
        subject=subject,
        body="",
    )


START_COMMIT = make_commit(START, "Стартовый коммит")
MODIFIED = FileHistoryEntry(
    commit=make_commit(H1, "Правка файла", parents=(H2,)),
    change_type=FileChangeType.MODIFIED,
    path="file.txt",
)
RENAMED = FileHistoryEntry(
    commit=make_commit(H2, "Переименование", parents=(START,)),
    change_type=FileChangeType.RENAMED,
    path="file.txt",
    old_path="old file.txt",
)
MERGE = FileHistoryEntry(
    commit=make_commit("3" * 40, "Merge", parents=("4" * 40, "5" * 40)),
    change_type=None,
    path="file.txt",
)

PAGE = FileHistoryPage(entries=(MODIFIED, RENAMED), has_more=False)


def test_initial_overlay_is_hidden(qt_app) -> None:
    overlay = FileHistoryOverlay()

    assert overlay.isHidden()
    assert overlay.entries == ()
    assert overlay.start_commit is None
    assert overlay.path is None
    assert overlay.selected_entry is None


def test_loading_state_shows_file_and_start_commit(qt_app) -> None:
    overlay = FileHistoryOverlay()

    overlay.show_loading(START_COMMIT, "file.txt")

    assert not overlay.isHidden()
    assert overlay.is_loading
    assert overlay.start_commit == START_COMMIT
    assert overlay.path == "file.txt"
    assert "Файл: file.txt" in overlay.path_label.text()
    assert START_COMMIT.short_hash in overlay.start_label.text()
    assert "Стартовый коммит" in overlay.start_label.text()
    assert "Загрузка" in overlay.status_label.text()
    assert overlay.entries_tree.topLevelItemCount() == 0
    assert not overlay.open_diff_button.isEnabled()
    assert overlay.load_more_button.isHidden()
    overlay.close()


def test_history_rows_show_date_author_commit_subject_status_and_path(
    qt_app,
) -> None:
    overlay = FileHistoryOverlay()

    overlay.show_history(START_COMMIT, "file.txt", PAGE)

    assert not overlay.isHidden()
    assert overlay.entries == PAGE.entries
    assert overlay.entries_tree.topLevelItemCount() == 2
    modified = overlay.entries_tree.topLevelItem(0)
    assert modified.text(0) == "02.01.2024 10:04"  # местное время Алтая (+07:00)
    assert modified.text(1) == "Автор"
    assert modified.text(2) == H1[:7]
    assert modified.text(3) == "Правка файла"
    assert modified.text(4) == "изменён"
    assert modified.text(5) == "file.txt"
    renamed = overlay.entries_tree.topLevelItem(1)
    assert renamed.text(4) == "переименован"
    assert renamed.text(5) == "old file.txt → file.txt"
    assert "Записей: 2" in overlay.status_label.text()
    overlay.close()


def test_selecting_entry_enables_diff_and_emits_it(qt_app) -> None:
    overlay = FileHistoryOverlay()
    overlay.show_history(START_COMMIT, "file.txt", PAGE)
    emitted: list[FileHistoryEntry] = []
    overlay.entry_diff_requested.connect(emitted.append)
    try:
        overlay.entries_tree.setCurrentItem(overlay.entries_tree.topLevelItem(0))
        assert overlay.selected_entry == MODIFIED
        assert overlay.open_diff_button.isEnabled()

        overlay.open_diff_button.click()
        assert emitted == [MODIFIED]
    finally:
        overlay.close()


def test_merge_change_has_no_diff_and_is_labelled(qt_app) -> None:
    overlay = FileHistoryOverlay()
    merge_page = FileHistoryPage(entries=(MERGE,), has_more=False)

    overlay.show_history(START_COMMIT, "file.txt", merge_page)
    overlay.entries_tree.setCurrentItem(overlay.entries_tree.topLevelItem(0))

    assert overlay.entries_tree.topLevelItem(0).text(4) == MERGE_CHANGE_TEXT
    assert overlay.selected_entry == MERGE
    assert not overlay.open_diff_button.isEnabled()
    assert "diff не предлагается" in overlay.open_diff_button.toolTip()
    overlay.close()


def test_empty_history_shows_a_clear_state(qt_app) -> None:
    overlay = FileHistoryOverlay()

    overlay.show_history(
        START_COMMIT, "missing.txt", FileHistoryPage(entries=(), has_more=False)
    )

    assert overlay.entries_tree.topLevelItemCount() == 0
    assert overlay.status_label.text() == EMPTY_HISTORY_TEXT
    assert not overlay.open_diff_button.isEnabled()
    assert overlay.load_more_button.isHidden()
    overlay.close()


def test_error_state_is_visible_and_clears_previous_entries(qt_app) -> None:
    overlay = FileHistoryOverlay()
    overlay.show_history(START_COMMIT, "file.txt", PAGE)

    overlay.show_error(START_COMMIT, "file.txt", "Не удалось загрузить историю файла.")

    assert overlay.entries_tree.topLevelItemCount() == 0
    assert overlay.entries == ()
    assert "Не удалось загрузить" in overlay.status_label.text()
    from git_visualizer.presentation.theme import colors
    assert colors()["delete_text"] in overlay.status_label.styleSheet()
    assert not overlay.load_more_button.isVisible()
    overlay.close()


def test_load_more_is_offered_only_when_more_entries_exist(qt_app) -> None:
    overlay = FileHistoryOverlay()
    calls: list[bool] = []
    overlay.load_more_requested.connect(lambda: calls.append(True))

    overlay.show_history(
        START_COMMIT, "file.txt", FileHistoryPage(entries=(MODIFIED,), has_more=True)
    )
    assert overlay.has_more
    assert not overlay.load_more_button.isHidden()
    assert overlay.load_more_button.isEnabled()

    overlay.load_more_button.click()
    assert calls == [True]

    overlay.set_loading_more(True)
    assert not overlay.load_more_button.isEnabled()
    overlay.close()


def test_appending_a_page_adds_entries_without_replacing_them(qt_app) -> None:
    overlay = FileHistoryOverlay()
    overlay.show_history(
        START_COMMIT, "file.txt", FileHistoryPage(entries=(MODIFIED,), has_more=True)
    )

    overlay.show_history(
        START_COMMIT,
        "file.txt",
        FileHistoryPage(entries=(RENAMED,), has_more=False),
        append=True,
    )

    assert overlay.entries == (MODIFIED, RENAMED)
    assert overlay.entries_tree.topLevelItemCount() == 2
    assert not overlay.has_more
    assert overlay.load_more_button.isHidden()
    overlay.close()


def test_escape_hides_overlay_and_requests_close(qt_app) -> None:
    overlay = FileHistoryOverlay()
    overlay.show_history(START_COMMIT, "file.txt", PAGE)
    calls: list[bool] = []
    overlay.close_requested.connect(lambda: calls.append(True))

    overlay._escape_shortcut.activated.emit()

    assert overlay.isHidden()
    assert calls == [True]


def test_single_close_button_follows_search_footer_and_has_hint(qt_app) -> None:
    overlay = FileHistoryOverlay()

    assert overlay.close_button.text() == "Закрыть"
    assert "Esc" in overlay.close_button.toolTip()


def test_reset_clears_state(qt_app) -> None:
    overlay = FileHistoryOverlay()
    overlay.show_history(START_COMMIT, "file.txt", PAGE)

    overlay.reset()

    assert overlay.isHidden()
    assert overlay.entries == ()
    assert overlay.start_commit is None
    assert overlay.path is None
    assert overlay.entries_tree.topLevelItemCount() == 0
    assert overlay.path_label.text() == ""
    assert overlay.start_label.text() == ""


# --- DiffOverlay: исторический diff ---


def test_file_history_diff_names_the_commit_and_the_base(qt_app) -> None:
    overlay = DiffOverlay()
    file_change = FileChange(
        path="file.txt", change_type=FileChangeType.MODIFIED, old_path=None
    )
    diff = Diff(
        path="file.txt",
        text="-old\n+new\n",
        base_commit_hash=H2,
    )
    try:
        overlay.show_file_history_diff(MODIFIED.commit, file_change, diff)

        assert not overlay.isHidden()
        assert MODIFIED.commit.short_hash in overlay.diff_view.header_label.text()
        assert "коммит" in overlay.diff_view.header_label.text()
        base_text = overlay.diff_view.base_label.text()
        assert MODIFIED.commit.short_hash in base_text
        assert H2[:7] in base_text
        assert "Исторический diff" in base_text
        assert "+new" in overlay.diff_view.text
    finally:
        overlay.close()


def test_file_history_diff_for_root_commit_mentions_empty_tree(qt_app) -> None:
    root = make_commit("9" * 40, "Root")
    overlay = DiffOverlay()
    file_change = FileChange(path="file.txt", change_type=FileChangeType.ADDED)
    try:
        overlay.show_file_history_diff(
            root, file_change, Diff(path="file.txt", text="+new\n")
        )

        assert "пустым деревом" in overlay.diff_view.base_label.text()
        assert root.short_hash in overlay.diff_view.base_label.text()
    finally:
        overlay.close()


def test_file_history_diff_helpers_are_stable() -> None:
    file_change = FileChange(path="file.txt", change_type=FileChangeType.MODIFIED)

    title = file_history_diff_title(MODIFIED.commit, file_change)
    base_text = file_history_diff_base_text(
        MODIFIED.commit, Diff(path="file.txt", text="", base_commit_hash=H2)
    )

    assert "file.txt" in title
    assert MODIFIED.commit.short_hash in title
    assert MODIFIED.commit.short_hash in base_text
    assert H2[:7] in base_text
